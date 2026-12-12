"""用户序列化、本地管理员校验、SSO 绑定隔离与审计落库服务。"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

import orjson
import structlog
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from portal.core.config import Settings
from portal.core.constants import (
    JOB_TITLE_ROLE_PRIORITY,
    JOB_TITLE_ROLES,
    JOB_TITLES,
    ROLES,
)
from portal.core.crypto import issuer_sha256_bytes, sha256_hex, verify_and_update_password
from portal.database import format_cst_date, utcnow_naive
from portal.models import (
    AuditLog,
    Department,
    ResearchGroup,
    User,
    UserAuthIdentity,
    UserPlatformCredential,
)
from portal.schemas.auth import PersonResponse, WhoamiResponse

_JOB_TITLE_SEPARATORS = re.compile(r"[,，;；、/\s]+")
_DEFAULT_JOB_TITLE_FIELDS: tuple[str, ...] = (
    "job_title_code",
    "job_title_codes",
    "job_title_code2",
    "job_title_code_2",
    "title_code",
    "title_code2",
    "post_code",
    "post_code2",
    "position_code",
    "duty_code",
    "job_code",
    "titleCode",
    "postCode",
    "positionCode",
    "dutyCode",
    "jobCode",
    "职务编号",
    "岗位编号",
    "职位编号",
)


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
    norm_expected = expected_issuer.strip().rstrip("/")
    if norm_expected and primary.issuer.strip().rstrip("/") != norm_expected:
        return "stale", primary.issuer, primary.subject
    return "current", primary.issuer, primary.subject


def _expand_job_title_parts(value: Any) -> list[str]:
    if value is None or isinstance(value, dict):
        return []
    if isinstance(value, (list, tuple, set)):
        parts: list[str] = []
        for item in value:
            parts.extend(_expand_job_title_parts(item))
        return parts
    return [part for part in _JOB_TITLE_SEPARATORS.split(str(value).strip()) if part]


def parse_job_title_codes(
    values: Mapping[str, Any] | None,
    *,
    fields_csv: str | None = None,
) -> list[str]:
    """从 OIDC claims / MSSO userinfo 收集职务编号，去重后最多保留 4 个。"""
    if not values:
        return []
    fields = (
        tuple(name.strip() for name in fields_csv.split(",") if name.strip())
        if fields_csv
        else _DEFAULT_JOB_TITLE_FIELDS
    )
    folded = {str(key).casefold(): val for key, val in values.items()}
    codes: list[str] = []
    for name in fields:
        for part in _expand_job_title_parts(folded.get(name.casefold())):
            code = part.strip().upper()[:32]
            if code and code not in codes:
                codes.append(code)
    return codes[:4]


def job_title_label(code: str | None) -> str:
    """职务编号 → 界面显示名；带 / 只取前半段，去掉括号内说明。"""
    label = JOB_TITLES.get(str(code or "").strip().upper(), "")
    if not label:
        return ""
    label = label.split("/", 1)[0].strip()
    return re.sub(r"（[^）]*）|\([^)]*\)", "", label).strip()


def role_from_job_title(
    values: Mapping[str, Any] | None,
    *,
    fields_csv: str | None = None,
) -> str:
    """职务编号映射到门户角色；多个编号跨级别时取权限较高者。"""
    roles = {
        JOB_TITLE_ROLES.get(code, "")
        for code in parse_job_title_codes(values, fields_csv=fields_csv)
    }
    for candidate in JOB_TITLE_ROLE_PRIORITY:
        if candidate in roles:
            return candidate
    return ""


def _job_title_view(
    raw_code: str | None, fallback_role_label: str
) -> tuple[str, list[str], str, list[str]]:
    codes = parse_job_title_codes({"job_title_code": raw_code}) if raw_code else []
    labels: list[str] = []
    for code in codes:
        label = job_title_label(code)
        if label and label not in labels:
            labels.append(label)
    return (
        ",".join(codes),
        codes,
        "、".join(labels) or fallback_role_label,
        labels,
    )


def serialize_person(
    user: User,
    *,
    department_name: str = "",
    group_name: str = "",
    identities: Sequence[UserAuthIdentity] = (),
    expected_issuer: str = "",
) -> PersonResponse:
    """构造与前端契约对齐的人员标准视图模型。"""
    state, _, _ = compute_identity_state(identities, expected_issuer)
    identity_labels = {
        "stale": "旧身份（需重绑）",
        "current": "院统一认证",
        "unbound": "未绑定",
    }
    role_label = ROLES.get(user.role_code, user.role_code)
    jt_code, jt_codes, jt_label, jt_labels = _job_title_view(
        user.job_title_code, role_label
    )
    return PersonResponse(
        id=str(user.id),
        user_id=str(user.id),
        code=user.employee_no or "",
        name=user.name,
        email=clean_email(user.email),
        department=department_name,
        group=group_name,
        role=role_label,
        role_code=user.role_code,
        job_title_code=jt_code,
        job_title_codes=jt_codes,
        job_title=jt_label,
        job_titles=jt_labels,
        status="启用" if user.status == "active" else "停用",
        bound=state != "unbound",
        identity_state=state,
        identity=identity_labels[state],
        created=format_cst_date(user.created_at),
        updated=format_cst_date(user.updated_at),
        last_login=format_cst_date(user.last_login_at, with_time=True),
        row_version=int(user.row_version),
    )


def serialize_whoami(user: User, *, department_name: str = "") -> WhoamiResponse:
    """构造 `/api/whoami` 与前端启动身份摘要视图模型。"""
    role_label = ROLES.get(user.role_code, user.role_code)
    jt_code, jt_codes, jt_label, jt_labels = _job_title_view(
        user.job_title_code, role_label
    )
    return WhoamiResponse(
        id=str(user.id),
        name=user.name,
        username=user.employee_no or "",
        person_code=user.employee_no or "",
        unit=department_name,
        email=clean_email(user.email),
        mobile="",
        roles=user.role_code,
        job_title_code=jt_code,
        job_title_codes=jt_codes,
        job_title=jt_label,
        job_titles=jt_labels,
    )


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
    """记录操作审计日志，超大详情自动截断保护。"""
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
    """严格隔离仅查询 local_password 身份记录，核验 Argon2id 密码并按需更新哈希参数。"""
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
) -> tuple[User, PersonResponse] | None:
    """加载用户、部门、课题组与认证方式并组装人员视图。"""
    row = (
        await session.execute(
            select(User, Department.name, ResearchGroup.name)
            .outerjoin(Department, Department.id == User.department_id)
            .outerjoin(ResearchGroup, ResearchGroup.id == User.primary_group_id)
            .options(selectinload(User.identities))
            .where(User.id == user_id)
        )
    ).first()
    if row is None:
        return None
    user, dept_name, group_name = row
    person = serialize_person(
        user,
        department_name=dept_name or "",
        group_name=group_name or "",
        identities=user.identities,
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

    ihash = issuer_sha256_bytes(issuer)
    ext_stmt = (
        select(UserAuthIdentity)
        .where(
            UserAuthIdentity.auth_type == auth_type,
            UserAuthIdentity.issuer_hash == ihash,
            UserAuthIdentity.subject == subject,
        )
        .with_for_update()
    )
    identity = await session.scalar(ext_stmt)

    user: User | None = None
    employee_changed = False
    if identity is not None:
        user_stmt = select(User).where(User.id == identity.user_id).with_for_update()
        user = await session.scalar(user_stmt)
    else:
        user_stmt = select(User).where(User.employee_no == employee).with_for_update()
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
    title_codes = parse_job_title_codes(claims, fields_csv=settings.portal_job_title_fields)
    job_title_code = ",".join(title_codes)[:128] or None
    existing_role = user.role_code if user is not None and user.role_code in ROLES else ""
    title_role = role_from_job_title(claims, fields_csv=settings.portal_job_title_fields)
    if existing_role in ("admin", "super_admin"):
        target_role = existing_role
    else:
        target_role = title_role or existing_role or "researcher"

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
            job_title_code=job_title_code,
            role_code=target_role,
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

        role_changed = user.role_code != target_role
        final_email = email or clean_email(user.email) or None
        changed = (
            user.name != name
            or clean_email(user.email) != (final_email or "")
            or user.department_id != dept_id
            or (user.job_title_code or "") != (job_title_code or "")
            or role_changed
            or employee_changed
        )
        user.name = name
        user.email = final_email
        user.department_id = dept_id
        user.job_title_code = job_title_code
        user.role_code = target_role
        user.last_login_at = now
        if role_changed:
            user.authz_revision += 1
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
            structlog.get_logger("portal.auth").warning(
                "sso_employee_changed_credentials_revoked",
                user_id=int(user.id),
                auth_type=auth_type,
            )

    await session.flush()
    return user
