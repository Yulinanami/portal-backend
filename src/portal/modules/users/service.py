"""人员维护（含强隔离、末位管理员守卫、工号变动清凭据）与角色统计服务。"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from email_validator import EmailNotValidError, validate_email
from fastapi import HTTPException
from sqlalchemy import delete, false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.auth.service import (
    DEMO_ISSUER,
    clean_email,
    compute_identity_state,
    load_user_bundle,
    serialize_person,
    write_audit_log,
from portal.auth.sso_platforms import resolve_effective_issuer
)
from portal.core.config import Settings
from portal.core.constants import ROLE_DESCRIPTIONS, ROLES
from portal.core.db import utcnow_naive
from portal.core.pagination import parse_page_args
from portal.core.security import assert_version
from portal.db.models import (
    Department,
    ResearchGroup,
    User,
    UserAuthIdentity,
    UserPlatformCredential,
)

LABEL_TO_ROLE = {label: code for code, label in ROLES.items()}


async def list_people(
    session: AsyncSession,
    settings: Settings,
    *,
    q: str = "",
    department: str = "",
    group: str = "",
    role: str = "",
    status: str = "",
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """服务端筛选与分页：关键字、部门、课题组、角色、状态全部下推到 SQL。"""
    p, s = parse_page_args(page, page_size, default_size=20, max_size=100)

    conds: list[Any] = []
    keyword = q.strip()
    if keyword:
        conds.append(
            or_(
                User.name.icontains(keyword, autoescape=True),
                User.employee_no.icontains(keyword, autoescape=True),
                User.email.icontains(keyword, autoescape=True),
            )
        )
    if department:
        conds.append(Department.name == department)
    if group:
        conds.append(ResearchGroup.name == group)
    if role:
        role_code = LABEL_TO_ROLE.get(role)
        conds.append(User.role_code == role_code if role_code else false())
    if status:
        status_code = {"启用": "active", "停用": "disabled"}.get(status)
        conds.append(User.status == status_code if status_code else false())

    total = int(
        (
            await session.scalar(
                select(func.count(User.id))
                .outerjoin(Department, Department.id == User.department_id)
                .outerjoin(ResearchGroup, ResearchGroup.id == User.primary_group_id)
                .where(*conds)
            )
        )
        or 0
    )
    if total == 0:
        return {"items": [], "page": p, "page_size": s, "total": 0}

    rows = (
        await session.execute(
            select(User, Department.name, ResearchGroup.name)
            .outerjoin(Department, Department.id == User.department_id)
            .outerjoin(ResearchGroup, ResearchGroup.id == User.primary_group_id)
            .where(*conds)
            .order_by(User.id.asc())
            .offset((p - 1) * s)
            .limit(s)
        )
    ).all()

    ids = [int(row[0].id) for row in rows]
    ident_map: dict[int, list[UserAuthIdentity]] = {}
    if ids:
        identities = (
            await session.scalars(
                select(UserAuthIdentity).where(UserAuthIdentity.user_id.in_(ids))
            )
        ).all()
        for ident in identities:
            ident_map.setdefault(ident.user_id, []).append(ident)

    expected = await resolve_effective_issuer(session, settings)
    items = [
        serialize_person(
            user,
            department_name=dept_name or "",
            group_name=group_name or "",
            identities=ident_map.get(user.id, ()),
            expected_issuer=expected,
        )
        for user, dept_name, group_name in rows
    ]
    return {"items": items, "page": p, "page_size": s, "total": total}


async def _ensure_organization(
    session: AsyncSession,
    department_name: str,
    group_name: str,
) -> tuple[int | None, int | None]:
    if not department_name:
        return None, None
    dept = await session.scalar(
        select(Department).where(Department.name == department_name).order_by(Department.id.asc())
    )
    if dept is None:
        dept = Department(code=f"portal-{uuid4().hex}", name=department_name, status="active")
        session.add(dept)
        await session.flush()
    if not group_name:
        return dept.id, None
    grp = await session.scalar(
        select(ResearchGroup)
        .where(ResearchGroup.name == group_name, ResearchGroup.department_id == dept.id)
        .order_by(ResearchGroup.id.asc())
    )
    if grp is None:
        grp = ResearchGroup(
            department_id=dept.id,
            code=f"portal-{uuid4().hex}",
            name=group_name,
            status="active",
        )
        session.add(grp)
        await session.flush()
    return dept.id, grp.id


async def _count_usable_admins(
    session: AsyncSession,
    settings: Settings,
    *,
    exclude_user_id: int | None = None,
) -> int:
    """统计可登录管理员（含激活态 local_password 与当前生效身份源的 SSO/OIDC 管理员）。"""
    issuer = await resolve_effective_issuer(session, settings)
    ext_cond = UserAuthIdentity.auth_type.in_(("oidc", "msso")) & UserAuthIdentity.subject.is_not(
        None
    ) & (UserAuthIdentity.issuer != DEMO_ISSUER)
    if issuer:
        ext_cond = ext_cond & (UserAuthIdentity.issuer == issuer)

    local_cond = (
        (UserAuthIdentity.auth_type == "local_password")
        & UserAuthIdentity.username.is_not(None)
        & UserAuthIdentity.password_hash.is_not(None)
    )
    stmt = (
        select(func.count(func.distinct(User.id)))
        .join(UserAuthIdentity, UserAuthIdentity.user_id == User.id)
        .where(
            User.role_code.in_(("admin", "super_admin")),
            User.status == "active",
            or_(ext_cond, local_cond),
        )
    if exclude_user_id is not None:
        stmt = stmt.where(User.id != exclude_user_id)
    cnt = await session.scalar(stmt)
    )
    return int(cnt or 0)


async def save_person(
    session: AsyncSession,
    *,
    actor: User,
    data: dict[str, Any],
    settings: Settings,
    request_id: str,
    client_ip: str,
    user_id: int | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    fields: dict[str, str] = {}
    for key in ("code", "name", "email", "department", "group"):
        val = data.get(key)
        limit = 64 if key == "code" else (254 if key == "email" else 120)
        if not isinstance(val, str) or len(val.strip()) > limit:
            raise HTTPException(422, "人员字段不完整或过长。")
        fields[key] = val.strip()
    fields["email"] = clean_email(fields["email"])

    if not fields["code"] or not fields["name"]:
        raise HTTPException(422, "工号和姓名不能为空。")
    if not fields["department"] and fields["group"]:
        raise HTTPException(422, "填写课题组时必须填写部门。")
    if fields["email"]:
        try:
            validate_email(fields["email"], check_deliverability=False)
        except EmailNotValidError as exc:
            raise HTTPException(422, "邮箱格式不正确。") from exc

    role_code = LABEL_TO_ROLE.get(str(data.get("role") or ""))
    status_label = data.get("status")
    if role_code is None or status_label not in ("启用", "停用"):
        raise HTTPException(422, "角色或状态不正确。")
    if role_code == "super_admin":
        raise HTTPException(403, "超级管理员不能通过人员管理分配。")
    target_status = "active" if status_label == "启用" else "disabled"

    use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
    old: User | None = None
    if user_id is not None:
        stmt = select(User).where(User.id == user_id)
        if use_for_update:
            stmt = stmt.with_for_update()
        old = await session.scalar(stmt)
        if old is None:
            raise HTTPException(404, "人员不存在。")
        assert_version(old.row_version, expected_version)
        if old.role_code == "super_admin":
            raise HTTPException(403, "超级管理员账号受保护，不能编辑或停用。")
        if old.id == actor.id and (role_code != "admin" or target_status != "active"):
            raise HTTPException(422, "不能停用或降级当前管理员。")
        if (
            old.role_code == "admin"
            and old.status == "active"
            and (role_code != "admin" or target_status != "active")
        ):
            remaining_admins = await _count_usable_admins(
                session, settings, exclude_user_id=old.id
            )
            if remaining_admins < 1:
                raise HTTPException(422, "必须保留至少一名可登录的管理员。")

    dup = await session.scalar(select(User.id).where(User.employee_no == fields["code"]))
    if dup is not None and (old is None or dup != old.id):
        raise HTTPException(409, "工号已存在。")

    dept_id, grp_id = await _ensure_organization(session, fields["department"], fields["group"])
    now = utcnow_naive()

    if old is not None:
        old_emp = old.employee_no or ""
        emp_changed = old_emp != fields["code"]
        authz_changed = (
            old.role_code != role_code
            or old.status != target_status
            or emp_changed
        )
        before_snap = {"role": old.role_code, "status": old.status}
        old.employee_no = fields["code"]
        old.name = fields["name"]
        old.email = fields["email"] or None
        old.department_id = dept_id
        old.primary_group_id = grp_id
        old.role_code = role_code
        old.status = target_status
        old.row_version += 1
        if authz_changed:
            old.authz_revision += 1
        old.updated_at = now
        if emp_changed:
            await session.execute(
                delete(UserPlatformCredential).where(UserPlatformCredential.user_id == old.id)
            )
        saved_id = old.id
        action = "people.update"
        detail: dict[str, Any] = {
            "code": fields["code"],
            "before": before_snap,
            "after": {"role": role_code, "status": target_status},
        }
    else:
        created = User(
            employee_no=fields["code"],
            name=fields["name"],
            email=fields["email"] or None,
            department_id=dept_id,
            primary_group_id=grp_id,
            role_code=role_code,
            status=target_status,
            authz_revision=1,
            row_version=1,
            created_at=now,
            updated_at=now,
        )
        session.add(created)
        await session.flush()
        saved_id = created.id
        action = "people.create"
        detail = {"code": fields["code"], "after": {"role": role_code, "status": target_status}}

    await write_audit_log(
        session,
        actor_user_id=actor.id,
        actor_name=actor.name,
        action=action,
        object_type="person",
        object_id=saved_id,
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail=detail,
    )
    await session.commit()

    effective_issuer = await resolve_effective_issuer(session, settings)
    bundle = await load_user_bundle(session, saved_id, expected_issuer=effective_issuer)
    assert bundle is not None
    return bundle[1]


async def unbind_person_identity(
    session: AsyncSession,
    *,
    actor: User,
    user_id: int,
    expected_version: int | None,
    settings: Settings,
    request_id: str,
    client_ip: str,
) -> dict[str, Any]:
    use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
    stmt = select(User).where(User.id == user_id)
    if use_for_update:
        stmt = stmt.with_for_update()
    target = await session.scalar(stmt)
    if target is None:
        raise HTTPException(404, "人员不存在。")
    assert_version(target.row_version, expected_version)
    if target.id == actor.id:
        raise HTTPException(400, "不能解绑当前登录账号。")
    if target.role_code == "super_admin":
        raise HTTPException(403, "超级管理员账号受保护，不能解绑。")

    identities = list(
        (
            await session.scalars(
                select(UserAuthIdentity).where(
                    UserAuthIdentity.user_id == target.id,
                    UserAuthIdentity.auth_type.in_(("oidc", "msso")),
                )
            )
        ).all()
    )
    effective_issuer = await resolve_effective_issuer(session, settings)
    state, issuer, _ = compute_identity_state(identities, effective_issuer)
    if state == "unbound":
        raise HTTPException(409, "该人员尚未绑定登录身份。")
    if state not in ("demo", "stale"):
        raise HTTPException(
            400,
            "当前身份与认证配置一致，不能在此解绑；如需重置请使用运维脚本。",
        )

    role_before = target.role_code
    role_after = "researcher" if (state == "demo" and target.role_code == "admin") else role_before
    for ident in identities:
        await session.delete(ident)
    target.role_code = role_after
    target.authz_revision += 1
    target.row_version += 1
    target.updated_at = utcnow_naive()

    await write_audit_log(
        session,
        actor_user_id=actor.id,
        actor_name=actor.name,
        action="people.unbind",
        object_type="person",
        object_id=target.id,
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail={
            "code": target.employee_no or "",
            "issuer": issuer,
            "identity_state": state,
            "role_before": role_before,
            "role_after": role_after,
        },
    )
    await session.commit()

    bundle = await load_user_bundle(session, target.id, expected_issuer=effective_issuer)
    assert bundle is not None
    return bundle[1]


async def role_statistics(session: AsyncSession) -> dict[str, Any]:
    demo_uids = (
        select(UserAuthIdentity.user_id)
        .where(UserAuthIdentity.issuer == DEMO_ISSUER)
        .scalar_subquery()
    )
    rows = (
        await session.execute(
            select(User.role_code, func.count(User.id))
            .where(User.status == "active", User.id.not_in(demo_uids))
            .group_by(User.role_code)
        )
    ).all()
    counts = {code: int(cnt) for code, cnt in rows}
    demo_count = int(
        (
            await session.scalar(
                select(func.count(func.distinct(UserAuthIdentity.user_id))).where(
                    UserAuthIdentity.issuer == DEMO_ISSUER
                )
            )
        )
        or 0
    )
    return {
        "items": [
            {
                "code": code,
                "name": label,
                "access_class": "admin" if code in ("admin", "super_admin") else "user",
                "count": counts.get(code, 0),
                "description": ROLE_DESCRIPTIONS.get(code, ""),
            }
            for code, label in ROLES.items()
        ],
        "demo_accounts": demo_count,
    }
