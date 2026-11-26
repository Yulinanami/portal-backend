"""用户序列化、本地管理员校验、SSO 绑定隔离与审计落库服务。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.config import Settings
from portal.core.constants import ROLES
from portal.core.crypto import sha256_hex, verify_and_update_password
from portal.core.db import format_cst_date, utcnow_naive
from portal.db.models import (
    AuditLog,
    Department,
    ResearchGroup,
    User,
    UserAuthIdentity,
    UserPlatformCredential,
)

DEMO_ISSUER = "urn:portal:local-demo"


def clean_email(value: str | None) -> str:
    text = str(value or "").strip()
    if text.casefold() in {"", "null", "none", "nil", "undefined", "nan", "-"}:
        return ""
    return text


def compute_identity_state(
    identities: Sequence[UserAuthIdentity],
    expected_issuer: str,
) -> tuple[str, str | None, str | None]:
    """识别用户当前的外部认证状态（排除 local_password）。"""
    ext = [i for i in identities if i.auth_type in ("oidc", "msso")]
    if not ext:
        return "unbound", None, None
    primary = ext[0]
    if not primary.issuer or not primary.subject:
        return "unbound", primary.issuer, primary.subject
    if primary.issuer == DEMO_ISSUER:
        return "demo", primary.issuer, primary.subject
    norm_expected = expected_issuer.strip().rstrip("/")
    if norm_expected and primary.issuer.strip().rstrip("/") != norm_expected:
        return "stale", primary.issuer, primary.subject
    return "current", primary.issuer, primary.subject


def serialize_person(
    user: User,
    *,
    department_name: str = "",
    group_name: str = "",
    identities: Sequence[UserAuthIdentity] = (),
    expected_issuer: str = "",
) -> dict[str, Any]:
    """构造与前端及历史接口完全对齐的 person 字典。"""
    state, issuer, subject = compute_identity_state(identities, expected_issuer)
    identity_labels = {
        "demo": "演示身份",
        "stale": "旧身份（需重绑）",
        "current": "院统一认证",
        "unbound": "未绑定",
    }
    person_id = str(subject) if (issuer == DEMO_ISSUER and subject) else str(user.id)
    return {
        "id": person_id,
        "user_id": str(user.id),
        "code": user.employee_no or "",
        "name": user.name,
        "email": clean_email(user.email),
        "department": department_name,
        "group": group_name,
        "role": ROLES.get(user.role_code, user.role_code),
        "role_code": user.role_code,
        "status": "启用" if user.status == "active" else "停用",
        "bound": state != "unbound",
        "identity_state": state,
        "identity": identity_labels[state],
        "created": format_cst_date(user.created_at),
        "updated": format_cst_date(user.updated_at),
        "last_login": format_cst_date(user.last_login_at, with_time=True),
        "row_version": int(user.row_version),
    }


def serialize_whoami(user: User, *, department_name: str = "") -> dict[str, Any]:
    return {
        "id": str(user.id),
        "name": user.name,
        "username": user.employee_no or "",
        "person_code": user.employee_no or "",
        "unit": department_name,
        "email": clean_email(user.email),
        "mobile": "",
        "roles": user.role_code,
    }


async def write_audit_log(
    session: AsyncSession,
    *,
    actor_user_id: int | None,
    actor_name: str | None,
    action: str,
    object_type: str | None,
    object_id: str | int | None,
    result: str,
    request_id: str,
    ip: str | None,
    detail: Any = None,
) -> None:
    import orjson

    payload = detail if isinstance(detail, dict) else {"value": detail}
    encoded = orjson.dumps(payload)
    if len(encoded) > 8192:
        payload = {"truncated": True, "keys": list(payload)[:50]}
    session.add(
        AuditLog(
            actor_user_id=actor_user_id,
            actor_name=actor_name,
            action=action,
            object_type=object_type,
            object_id=str(object_id) if object_id is not None else None,
            result=result,
            request_id=request_id or "-",
            ip=ip[:45] if ip else None,
            detail=payload,
            created_at=utcnow_naive(),
        )
    )


async def authenticate_local_admin(
    session: AsyncSession,
    username: str,
    password: str,
) -> User | None:
    """严格隔离仅查询 local_password 身份记录，核验后自动将旧 PBKDF2 静默升级至 Argon2。"""
    uname = username.strip()
    if not uname or not password:
        return None
    identity = await session.scalar(
        select(UserAuthIdentity).where(
            UserAuthIdentity.auth_type == "local_password",
            UserAuthIdentity.username == uname,
        )
    )
    if identity is None:
        return None
    user = await session.get(User, identity.user_id)
    if (
        user is None
        or user.status != "active"
        or user.role_code not in ("admin", "super_admin")
    ):
        return None
    verified, upgraded_hash = verify_and_update_password(password, identity.password_hash)
    if not verified:
        return None

    now = utcnow_naive()
    if upgraded_hash is not None:
        identity.password_hash = upgraded_hash
    identity.last_used_at = now
    user.last_login_at = now
    await session.flush()
    return user


async def load_user_bundle(
    session: AsyncSession,
    user_id: int,
    *,
    expected_issuer: str,
) -> tuple[User, dict[str, Any]] | None:
    """加载用户、部门、课题组与认证方式并组装 person 视图。"""
    user = await session.get(User, user_id)
    if user is None:
        return None
    dept_name = ""
    if user.department_id is not None:
        dept = await session.get(Department, user.department_id)
        dept_name = dept.name if dept is not None else ""
    group_name = ""
    if user.primary_group_id is not None:
        grp = await session.get(ResearchGroup, user.primary_group_id)
        group_name = grp.name if grp is not None else ""
    identities = list(
        (
            await session.scalars(
                select(UserAuthIdentity).where(UserAuthIdentity.user_id == user.id)
            )
        ).all()
    )
    person = serialize_person(
        user,
        department_name=dept_name,
        group_name=group_name,
        identities=identities,
        expected_issuer=expected_issuer,
    )
    return user, person


async def bind_sso_user(
    session: AsyncSession,
    *,
    auth_type: str,
    claims: dict[str, Any],
    settings: Settings,
) -> User:
    """严格隔离绑定 SSO/OIDC 账号；禁止撞号覆盖 local_password，改工号同步撤旧令牌。"""
    issuer = str(claims.get("issuer") or "").strip().rstrip("/")
    subject = str(claims.get("subject") or "").strip()
    employee = str(claims.get("employee") or "").strip()
    if (
        not issuer
        or not subject
        or not employee
        or len(issuer) > 512
        or len(subject) > 128
        or len(employee) > 64
    ):
        raise HTTPException(401, "身份源返回的人员标识无效。")

    use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"

    from portal.core.crypto import issuer_sha256_bytes

    ihash = issuer_sha256_bytes(issuer)
    ext_stmt = select(UserAuthIdentity).where(
        UserAuthIdentity.auth_type == auth_type,
        UserAuthIdentity.issuer_hash == ihash,
        UserAuthIdentity.subject == subject,
    )
    if use_for_update:
        ext_stmt = ext_stmt.with_for_update()
    identity = await session.scalar(ext_stmt)

    user: User | None = None
    employee_changed = False
    if identity is not None:
        user_stmt = select(User).where(User.id == identity.user_id)
        if use_for_update:
            user_stmt = user_stmt.with_for_update()
        user = await session.scalar(user_stmt)
    else:
        user_stmt = select(User).where(User.employee_no == employee)
        if use_for_update:
            user_stmt = user_stmt.with_for_update()
        user = await session.scalar(user_stmt)
        if user is not None:
            existing_ids = list(
                (
                    await session.scalars(
                        select(UserAuthIdentity).where(UserAuthIdentity.user_id == user.id)
                    )
                ).all()
            )
            if any(row.auth_type == "local_password" for row in existing_ids):
                raise HTTPException(409, "此工号已被本地管理员账号使用，不允许与统一认证自动合并。")
            if any(row.auth_type == auth_type for row in existing_ids):
                raise HTTPException(409, "此工号已有其他身份绑定，请联系管理员核对。")

    if user is not None and user.status != "active":
        raise HTTPException(403, "当前账号已停用。")

    name = str(claims.get("name") or employee)[:120]
    dept_name = str(claims.get("department") or "").strip()[:120]
    dept_id = user.department_id if user is not None else None
    if dept_name and dept_id is None:
        existing_dept = await session.scalar(
            select(Department).where(Department.name == dept_name).order_by(Department.id)
        )
        if existing_dept is not None:
            dept_id = existing_dept.id
        else:
            new_dept = Department(
                code=f"sso-{sha256_hex(dept_name)[:24]}",
                name=dept_name,
                status="active",
            )
            session.add(new_dept)
            await session.flush()
            dept_id = new_dept.id

    email = clean_email(str(claims.get("email") or "")) or None
    now = utcnow_naive()

    if user is None:
        user = User(
            employee_no=employee,
            name=name,
            email=email,
            department_id=dept_id,
            role_code="researcher",
            status="active",
            authz_revision=1,
            row_version=1,
            last_login_at=now,
        )
        session.add(user)
        await session.flush()
        identity = UserAuthIdentity(
            user_id=user.id,
            auth_type=auth_type,
            issuer=issuer,
            subject=subject,
            is_verified=1,
            last_used_at=now,
        )
        session.add(identity)
    else:
        if user.employee_no and user.employee_no != employee:
            employee_changed = True
            user.employee_no = employee
            user.authz_revision += 1
        elif not user.employee_no:
            user.employee_no = employee

        final_email = email or clean_email(user.email) or None
        changed = (
            user.name != name
            or clean_email(user.email) != (final_email or "")
            or user.department_id != dept_id
            or employee_changed
        )
        user.name = name
        user.email = final_email
        user.department_id = dept_id
        user.last_login_at = now
        if changed:
            user.row_version += 1

        if identity is None:
            session.add(
                UserAuthIdentity(
                    user_id=user.id,
                    auth_type=auth_type,
                    issuer=issuer,
                    subject=subject,
                    is_verified=1,
                    last_used_at=now,
                )
            )
        else:
            identity.issuer = issuer
            identity.last_used_at = now

        if employee_changed:
            await session.execute(
                delete(UserPlatformCredential).where(UserPlatformCredential.user_id == user.id)
            )

    await session.flush()
    return user
