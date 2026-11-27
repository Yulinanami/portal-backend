"""老库（v1/V2.1 MySQL/SQLite）只读抽取、清洗加密并幂等迁入新库与 Docker Volume。"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import orjson
from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from portal.auth.service import DEMO_ISSUER, clean_email
from portal.core.config import get_settings
from portal.core.constants import DEFAULT_MESSAGE_TYPES, DEFAULT_PLATFORMS, ROLES
from portal.core.crypto import TokenCipher, sha256_bytes_hex
from portal.core.db import utcnow_naive
from portal.db.models import (
    AboutPage,
    AuditLog,
    Department,
    ExternalAppRef,
    Manual,
    ManualVersion,
    NewsArticle,
    NewsAsset,
    NewsCategory,
    Notification,
    Platform,
    PlatformFeature,
    ResearchGroup,
    SystemSetting,
    User,
    UserAuthIdentity,
    UserFavorite,
    UserPlatformCredential,
)
from portal.modules.news.service import MIME_EXTENSIONS, detect_image_mime

PLATFORM_DEFAULTS_MAP = {item["code"]: item for item in DEFAULT_PLATFORMS}
PLATFORM_CODE_ALIAS = {"assistant": "research", "datacraft": "data"}
_ASSET_LINK_RE = re.compile(r"/api/v1/news/assets/(\d+)(?![0-9])")


@dataclass(slots=True)
class MigrationStats:
    """ETL 迁移统计结果。"""

    dry_run: bool
    departments: int = 0
    research_groups: int = 0
    users_migrated: int = 0
    users_skipped_demo: int = 0
    auth_identities: int = 0
    platform_credentials: int = 0
    platforms: int = 0
    platform_features: int = 0
    system_settings: int = 0
    news_assets_written: int = 0
    news_categories: int = 0
    news_articles: int = 0
    about_pages: int = 0
    manuals: int = 0
    manual_versions: int = 0
    external_app_refs: int = 0
    user_favorites: int = 0
    notifications: int = 0
    audit_logs: int = 0


def normalize_async_db_url(raw_url: str) -> str:
    """将常见 mysql/sqlite URL 归一化为异步驱动连接串。"""
    cleaned = raw_url.strip()
    if cleaned.startswith("mysql://"):
        return "mysql+asyncmy://" + cleaned[len("mysql://") :]
    if cleaned.startswith("mysql+pymysql://"):
        return "mysql+asyncmy://" + cleaned[len("mysql+pymysql://") :]
    if cleaned.startswith("sqlite:///"):
        return "sqlite+aiosqlite:///" + cleaned[len("sqlite:///") :]
    return cleaned


def _redact_db_url(raw_url: str) -> str:
    parts = urlsplit(raw_url)
    if parts.password:
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
        user = parts.username or ""
        netloc = f"{user}:***@{host}{port}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))
    return raw_url


def _coerce_dt(value: Any, *, fallback: datetime | None = None) -> datetime | None:
    if value is None:
        return fallback
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    text_val = str(value).strip()
    if not text_val:
        return fallback
    try:
        parsed = datetime.fromisoformat(text_val.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=None) if parsed.tzinfo else parsed
    except ValueError:
        return fallback


def _coerce_json(value: Any, default: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return default
    return default


def _write_asset_atomic_verified(assets_dir: Path, raw: bytes, rel_path: str, digest: str) -> None:
    dest = assets_dir / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and sha256_bytes_hex(dest.read_bytes()) == digest:
        return
    fd, tmp_name = tempfile.mkstemp(prefix=".mig-", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        os.replace(tmp_path, dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    if sha256_bytes_hex(dest.read_bytes()) != digest:
        raise RuntimeError(f"落盘新闻图片 SHA256 校验失败: {dest}")


async def _get_source_tables(engine: AsyncEngine) -> set[str]:
    def _inspect(conn: Connection) -> set[str]:
        return set(inspect(conn).get_table_names())

    async with engine.connect() as conn:
        return await conn.run_sync(_inspect)


async def _fetch_source_rows(
    engine: AsyncEngine,
    existing_tables: set[str],
    table_name: str,
    *,
    order_by: str = "",
) -> list[dict[str, Any]]:
    if table_name not in existing_tables:
        return []
    suffix = f" ORDER BY {order_by}" if order_by else ""
    async with engine.connect() as conn:
        result = await conn.execute(text(f"SELECT * FROM `{table_name}`{suffix}"))
        return [dict(row) for row in result.mappings().all()]


def _is_demo_user(row: dict[str, Any]) -> bool:
    issuer = str(row.get("issuer") or "").strip()
    emp = str(row.get("employee_no") or "").strip().upper()
    return issuer == DEMO_ISSUER or emp.startswith("DEMO-")


async def _check_target_ready(engine: AsyncEngine) -> None:
    def _has_tables(conn: Connection) -> set[str]:
        return set(inspect(conn).get_table_names())

    async with engine.connect() as conn:
        tables = await conn.run_sync(_has_tables)
    required = {"departments", "research_groups", "users", "platforms", "news_assets"}
    if not required.issubset(tables):
        missing = sorted(required - tables)
        raise RuntimeError(
            f"目标库缺少新表 {missing}，请先执行 `alembic upgrade head` 初始化表结构。"
        )


def _norm_str(val: Any) -> str:
    return str(val or "").strip()


def _opt_int(val: Any, default: int = 1) -> int:
    if val is None or val == "":
        return default
    return int(val)


async def _migrate_org_and_users(
    source_engine: AsyncEngine,
    src_tables: set[str],
    target: AsyncSession,
    *,
    cipher: TokenCipher,
    include_demo: bool,
    stats: MigrationStats,
) -> tuple[dict[int, int], dict[int, int], dict[int, int]]:
    now = utcnow_naive()
    dept_id_map: dict[int, int] = {}
    for row in await _fetch_source_rows(source_engine, src_tables, "departments", order_by="id"):
        did = int(row["id"])
        dept_code = _norm_str(row["code"])
        dept = await target.scalar(select(Department).where(Department.code == dept_code))
        status_val = "disabled" if row.get("status") == "disabled" else "active"
        if dept is None:
            dept = Department(
                code=dept_code,
                name=_norm_str(row["name"]),
                status=status_val,
                created_at=_coerce_dt(row.get("created_at"), fallback=now) or now,
                updated_at=_coerce_dt(row.get("updated_at"), fallback=now) or now,
            )
            if await target.get(Department, did) is None:
                dept.id = did
            target.add(dept)
        else:
            dept.name = _norm_str(row["name"])
            dept.status = status_val
        await target.flush()
        dept_id_map[did] = int(dept.id)
        stats.departments += 1

    group_id_map: dict[int, int] = {}
    for row in await _fetch_source_rows(
        source_engine, src_tables, "research_groups", order_by="id"
    ):
        gid = int(row["id"])
        raw_did = row.get("department_id")
        did_val = dept_id_map.get(int(raw_did)) if raw_did is not None else None
        grp_code = _norm_str(row["code"])
        grp = await target.scalar(select(ResearchGroup).where(ResearchGroup.code == grp_code))
        status_val = "disabled" if row.get("status") == "disabled" else "active"
        if grp is None:
            grp = ResearchGroup(
                department_id=did_val,
                code=grp_code,
                name=_norm_str(row["name"]),
                status=status_val,
                created_at=_coerce_dt(row.get("created_at"), fallback=now) or now,
                updated_at=_coerce_dt(row.get("updated_at"), fallback=now) or now,
            )
            if await target.get(ResearchGroup, gid) is None:
                grp.id = gid
            target.add(grp)
        else:
            grp.department_id = did_val
            grp.name = _norm_str(row["name"])
            grp.status = status_val
        await target.flush()
        group_id_map[gid] = int(grp.id)
        stats.research_groups += 1

    raw_users = await _fetch_source_rows(source_engine, src_tables, "portal_users", order_by="id")
    candidate_users: list[dict[str, Any]] = []
    missing_ident_ids: list[int] = []
    for row in raw_users:
        if not include_demo and _is_demo_user(row):
            stats.users_skipped_demo += 1
            continue
        has_emp = bool(_norm_str(row.get("employee_no")))
        has_local = bool(_norm_str(row.get("auth_email")) and _norm_str(row.get("hashed_password")))
        has_sso = bool(_norm_str(row.get("issuer")) and _norm_str(row.get("subject")))
        if not (has_emp or has_local or has_sso):
            missing_ident_ids.append(int(row["id"]))
        candidate_users.append(row)
    if missing_ident_ids:
        raise ValueError(
            f"旧库存在缺少业务身份标识的账号 {missing_ident_ids}，无法幂等重跑，已中止迁移。"
        )

    user_id_map: dict[int, int] = {}
    for row in candidate_users:
        uid = int(row["id"])
        raw_emp = _norm_str(row.get("employee_no"))
        emp = raw_emp or None
        raw_did = row.get("department_id")
        did_val = dept_id_map.get(int(raw_did)) if raw_did is not None else None
        raw_gid = row.get("primary_group_id")
        gid_val = group_id_map.get(int(raw_gid)) if raw_gid is not None else None
        role = _norm_str(row.get("role_code"))
        if role not in ROLES:
            role = "researcher"
        status_val = "disabled" if row.get("status") == "disabled" else "active"
        cleaned_mail = clean_email(row.get("email")) or None
        auth_email = _norm_str(row.get("auth_email"))
        pwd_hash = _norm_str(row.get("hashed_password"))
        issuer = _norm_str(row.get("issuer"))
        subject = _norm_str(row.get("subject"))

        # 先按所有非空业务身份全量校验，命中多个不同账号时中止，避免仅凭首项错挂。
        matched_users: dict[int, User] = {}
        if emp is not None:
            by_emp = await target.scalar(select(User).where(User.employee_no == emp))
            if by_emp is not None:
                matched_users[int(by_emp.id)] = by_emp
        if auth_email:
            ident_uid = await target.scalar(
                select(UserAuthIdentity.user_id).where(
                    UserAuthIdentity.auth_type == "local_password",
                    UserAuthIdentity.username == auth_email,
                )
            )
            if ident_uid is not None:
                by_local = await target.get(User, int(ident_uid))
                if by_local is not None:
                    matched_users[int(by_local.id)] = by_local
        if issuer and subject:
            ext_type = "msso" if issuer.rstrip("/").endswith("/msso") else "oidc"
            ident_uid = await target.scalar(
                select(UserAuthIdentity.user_id).where(
                    UserAuthIdentity.auth_type == ext_type,
                    UserAuthIdentity.issuer == issuer,
                    UserAuthIdentity.subject == subject,
                )
            )
            if ident_uid is not None:
                by_sso = await target.get(User, int(ident_uid))
                if by_sso is not None:
                    matched_users[int(by_sso.id)] = by_sso

        if len(matched_users) > 1:
            raise ValueError(
                f"旧库用户 id={uid} 的业务身份在目标库命中多个不同账号 "
                f"{sorted(matched_users)}，已中止迁移。"
            )
        user: User | None = next(iter(matched_users.values()), None)

        if user is None:
            user = User(
                employee_no=emp,
                name=_norm_str(row.get("name")) or (emp or f"用户{uid}"),
                email=cleaned_mail,
                department_id=did_val,
                primary_group_id=gid_val,
                role_code=role,
                status=status_val,
                authz_revision=max(1, int(row.get("authz_revision") or 1)),
                row_version=max(1, int(row.get("row_version") or 1)),
                last_login_at=_coerce_dt(row.get("last_login_at")),
                created_at=_coerce_dt(row.get("created_at"), fallback=now) or now,
                updated_at=_coerce_dt(row.get("updated_at"), fallback=now) or now,
            )
            if await target.get(User, uid) is None:
                user.id = uid
            target.add(user)
        else:
            user.name = _norm_str(row.get("name")) or user.name
            user.email = cleaned_mail
            user.department_id = did_val
            user.primary_group_id = gid_val
            user.role_code = role
            user.status = status_val
            user.authz_revision = max(user.authz_revision, int(row.get("authz_revision") or 1))
            user.last_login_at = _coerce_dt(row.get("last_login_at")) or user.last_login_at
        await target.flush()
        user_id_map[uid] = int(user.id)
        stats.users_migrated += 1

        # 拆分本地密码账号身份（保留老库 PBKDF2，登录后由 pwdlib 自动升级为 Argon2）
        if auth_email and pwd_hash:
            local_ident = await target.scalar(
                select(UserAuthIdentity).where(
                    UserAuthIdentity.auth_type == "local_password",
                    UserAuthIdentity.username == auth_email,
                )
            )
            if local_ident is not None and int(local_ident.user_id) != int(user.id):
                raise ValueError(
                    f"本地账号 {auth_email} 已绑定目标用户 {local_ident.user_id}，"
                    f"与源用户 id={uid}->{user.id} 冲突。"
                )
            existing_user_local = await target.scalar(
                select(UserAuthIdentity).where(
                    UserAuthIdentity.user_id == user.id,
                    UserAuthIdentity.auth_type == "local_password",
                )
            )
            if (
                existing_user_local is not None
                and _norm_str(existing_user_local.username) != auth_email
            ):
                raise ValueError(
                    f"目标用户 {user.id} 已绑定另一本地账号 {existing_user_local.username}，"
                    f"与 {auth_email} 冲突。"
                )
            if local_ident is None:
                target.add(
                    UserAuthIdentity(
                        user_id=user.id,
                        auth_type="local_password",
                        issuer=None,
                        subject=None,
                        username=auth_email,
                        password_hash=pwd_hash,
                        is_verified=1,
                        last_used_at=_coerce_dt(row.get("last_login_at")),
                        created_at=_coerce_dt(row.get("created_at"), fallback=now) or now,
                        updated_at=now,
                    )
                )
                stats.auth_identities += 1

        # 拆分 OIDC / MSSO 身份
        if issuer and subject:
            auth_type = "msso" if issuer.rstrip("/").endswith("/msso") else "oidc"
            ext_ident = await target.scalar(
                select(UserAuthIdentity).where(
                    UserAuthIdentity.user_id == user.id,
                    UserAuthIdentity.auth_type == auth_type,
                )
            )
            if ext_ident is not None and (
                _norm_str(ext_ident.issuer) != issuer or _norm_str(ext_ident.subject) != subject
            ):
                raise ValueError(
                    f"目标用户 {user.id} 已绑定另一 {auth_type} 主体 "
                    f"{ext_ident.issuer}:{ext_ident.subject}，与源用户 id={uid} 冲突。"
                )
            if ext_ident is None:
                target.add(
                    UserAuthIdentity(
                        user_id=user.id,
                        auth_type=auth_type,
                        issuer=issuer,
                        subject=subject,
                        username=None,
                        password_hash=None,
                        is_verified=_opt_int(row.get("is_verified"), 1),
                        last_used_at=_coerce_dt(row.get("last_login_at")),
                        created_at=_coerce_dt(row.get("created_at"), fallback=now) or now,
                        updated_at=now,
                    )
                )
                stats.auth_identities += 1

        # 将明文 newapi_token 用新 PORTAL_SECRET_KEY Fernet 加密后迁入凭据表
        newapi_tok = _norm_str(row.get("newapi_token"))
        if newapi_tok:
            cred = await target.scalar(
                select(UserPlatformCredential).where(
                    UserPlatformCredential.user_id == user.id,
                    UserPlatformCredential.platform_code == "newapi",
                )
            )
            ext_uid = (
                str(row["newapi_user_id"]) if row.get("newapi_user_id") not in (None, "") else None
            )
            encrypted = cipher.encrypt_text(newapi_tok)
            if cred is None:
                target.add(
                    UserPlatformCredential(
                        user_id=user.id,
                        platform_code="newapi",
                        external_user_id=ext_uid,
                        bound_employee_no=emp,
                        encrypted_secret=encrypted,
                        created_at=now,
                        updated_at=now,
                    )
                )
                stats.platform_credentials += 1
            else:
                cred.external_user_id = ext_uid
                cred.bound_employee_no = emp
                cred.encrypted_secret = encrypted
                cred.updated_at = now

    await target.flush()
    return dept_id_map, group_id_map, user_id_map


async def _migrate_platforms_and_settings(
    source_engine: AsyncEngine,
    src_tables: set[str],
    target: AsyncSession,
    *,
    user_id_map: dict[int, int],
    stats: MigrationStats,
) -> None:
    now = utcnow_naive()
    endpoint_rows = await _fetch_source_rows(source_engine, src_tables, "portal_endpoints")
    endpoints_map = {
        _norm_str(r.get("code")): _norm_str(r.get("base_url")).rstrip("/")
        for r in endpoint_rows
        if _norm_str(r.get("code"))
    }

    plat_id_map: dict[int, int] = {}
    for row in await _fetch_source_rows(source_engine, src_tables, "platforms", order_by="id"):
        old_pid = int(row["id"])
        raw_code = _norm_str(row["code"])
        code = PLATFORM_CODE_ALIAS.get(raw_code, raw_code)
        tpl = PLATFORM_DEFAULTS_MAP.get(code)
        upd_raw = row.get("updated_by")
        upd_by = user_id_map.get(int(upd_raw)) if upd_raw is not None else None
        base_url = endpoints_map.get(code) or endpoints_map.get(raw_code) or ""
        entry_url = _norm_str(row.get("entry_url")) or None
        if code in ("research", "data") and not base_url and entry_url:
            base_url = entry_url.rstrip("/")

        plat = await target.scalar(select(Platform).where(Platform.code == code))
        if plat is None:
            plat = Platform(
                id=old_pid,
                code=code,
                slug=tpl["slug"] if tpl else code,
                name=_norm_str(row.get("name")) or (tpl["name"] if tpl else code),
                short_name=tpl["short_name"] if tpl else _norm_str(row.get("name")),
                color=tpl["color"] if tpl else "blue",
                summary=tpl["summary"] if tpl else "",
                ref_label=tpl["ref_label"] if tpl else "",
                state=_norm_str(row.get("state")) or "not_connected",
                enabled=_opt_int(row.get("enabled"), 1),
                base_url=base_url,
                entry_url=entry_url,
                auth_label=tpl["auth_label"] if tpl else "",
                sort_order=tpl["sort_order"] if tpl else 100,
                row_version=max(1, int(row.get("row_version") or 1)),
                updated_by=upd_by,
                created_at=_coerce_dt(row.get("created_at"), fallback=now) or now,
                updated_at=_coerce_dt(row.get("updated_at"), fallback=now) or now,
            )
            target.add(plat)
            await target.flush()
        else:
            plat.name = _norm_str(row.get("name")) or plat.name
            plat.state = _norm_str(row.get("state")) or plat.state
            plat.enabled = _opt_int(row.get("enabled"), plat.enabled)
            if base_url:
                plat.base_url = base_url
            if entry_url is not None:
                plat.entry_url = entry_url
            plat.row_version = max(plat.row_version, int(row.get("row_version") or 1))
            plat.updated_by = upd_by
        plat_id_map[old_pid] = int(plat.id)
        stats.platforms += 1

    # 补充 portal_endpoints 中的 model / bridge（老库 platforms 未必有独立行）
    for code in ("model", "bridge"):
        if code in endpoints_map or code in PLATFORM_DEFAULTS_MAP:
            plat = await target.scalar(select(Platform).where(Platform.code == code))
            base_url = endpoints_map.get(code, "")
            tpl = PLATFORM_DEFAULTS_MAP.get(code)
            if plat is None and tpl is not None:
                target.add(
                    Platform(
                        code=code,
                        slug=tpl["slug"],
                        name=tpl["name"],
                        short_name=tpl["short_name"],
                        color=tpl["color"],
                        summary=tpl["summary"],
                        ref_label=tpl["ref_label"],
                        state="connected" if base_url else tpl["state"],
                        enabled=tpl["enabled"],
                        base_url=base_url,
                        entry_url=None,
                        auth_label=tpl["auth_label"],
                        sort_order=tpl["sort_order"],
                    )
                )
                stats.platforms += 1
            elif plat is not None and base_url:
                plat.base_url = base_url
                plat.state = "connected"

    for frow in await _fetch_source_rows(
        source_engine, src_tables, "platform_features", order_by="id"
    ):
        old_pid = int(frow["platform_id"])
        target_pid = plat_id_map.get(old_pid)
        if target_pid is None:
            continue
        fcode = _norm_str(frow.get("feature_code"))
        feat = await target.scalar(
            select(PlatformFeature).where(
                PlatformFeature.platform_id == target_pid,
                PlatformFeature.feature_code == fcode,
            )
        )
        eurl = _norm_str(frow.get("entry_url")) or None
        sort_order = _opt_int(frow.get("sort"), 100)
        if feat is None:
            target.add(
                PlatformFeature(
                    platform_id=target_pid,
                    feature_code=fcode,
                    name=_norm_str(frow.get("name")),
                    entry_url=eurl,
                    enabled=_opt_int(frow.get("enabled"), 1),
                    sort_order=sort_order,
                    row_version=max(1, int(frow.get("row_version") or 1)),
                    updated_at=_coerce_dt(frow.get("updated_at"), fallback=now) or now,
                )
            )
            stats.platform_features += 1
        else:
            feat.name = _norm_str(frow.get("name")) or feat.name
            feat.entry_url = eurl
            feat.enabled = _opt_int(frow.get("enabled"), feat.enabled)
            feat.sort_order = sort_order
            feat.row_version = max(feat.row_version, int(frow.get("row_version") or 1))

    for srow in await _fetch_source_rows(source_engine, src_tables, "portal_settings"):
        if int(srow.get("id") or 1) != 1:
            continue
        mtypes = _coerce_json(srow.get("message_types"), list(DEFAULT_MESSAGE_TYPES))
        if not isinstance(mtypes, list):
            mtypes = list(DEFAULT_MESSAGE_TYPES)
        upd_raw = srow.get("updated_by")
        upd_by = user_id_map.get(int(upd_raw)) if upd_raw is not None else None
        sys_row = await target.get(SystemSetting, 1)
        if sys_row is None:
            target.add(
                SystemSetting(
                    id=1,
                    message_types=[str(x) for x in mtypes],
                    manual_library_version=max(1, int(srow.get("manual_library_version") or 1)),
                    row_version=max(1, int(srow.get("row_version") or 1)),
                    updated_by=upd_by,
                    updated_at=_coerce_dt(srow.get("updated_at"), fallback=now) or now,
                )
            )
        else:
            sys_row.message_types = [str(x) for x in mtypes]
            sys_row.manual_library_version = max(
                sys_row.manual_library_version, int(srow.get("manual_library_version") or 1)
            )
            sys_row.row_version = max(sys_row.row_version, int(srow.get("row_version") or 1))
            sys_row.updated_by = upd_by
        stats.system_settings += 1
    await target.flush()


async def _migrate_content_tables(
    source_engine: AsyncEngine,
    src_tables: set[str],
    target: AsyncSession,
    *,
    assets_dir: Path,
    user_id_map: dict[int, int],
    dry_run: bool,
    stats: MigrationStats,
) -> None:
    now = utcnow_naive()
    asset_id_remap: dict[int, int] = {}
    for row in await _fetch_source_rows(
        source_engine, src_tables, "portal_news_assets", order_by="id"
    ):
        old_aid = int(row["id"])
        raw_bytes = bytes(row["bytes"]) if row.get("bytes") is not None else b""
        actual_sha = sha256_bytes_hex(raw_bytes)
        detected_mime = detect_image_mime(raw_bytes) or _norm_str(row.get("mime")) or "image/png"
        ext = MIME_EXTENSIONS.get(detected_mime, "bin")
        rel_path = f"{actual_sha[:2]}/{actual_sha}.{ext}"

        if not dry_run:
            await asyncio.to_thread(
                _write_asset_atomic_verified, assets_dir, raw_bytes, rel_path, actual_sha
            )

        existing = await target.scalar(select(NewsAsset).where(NewsAsset.sha256 == actual_sha))
        if existing is not None:
            asset_id_remap[old_aid] = int(existing.id)
        else:
            asset = NewsAsset(
                sha256=actual_sha,
                mime=detected_mime,
                size_bytes=len(raw_bytes),
                storage_rel_path=rel_path,
                created_at=_coerce_dt(row.get("created_at"), fallback=now) or now,
            )
            if await target.get(NewsAsset, old_aid) is None:
                asset.id = old_aid
            target.add(asset)
            await target.flush()
            asset_id_remap[old_aid] = int(asset.id)
        stats.news_assets_written += 1

    cat_id_map: dict[int, int] = {}
    for crow in await _fetch_source_rows(
        source_engine, src_tables, "portal_news_categories", order_by="id"
    ):
        old_cid = int(crow["id"])
        code = _norm_str(crow["code"])
        cat = await target.scalar(select(NewsCategory).where(NewsCategory.code == code))
        if cat is None:
            cat = NewsCategory(
                code=code,
                name=_norm_str(crow["name"]),
                sort_order=int(crow.get("sort_order") or 0),
                is_visible=_opt_int(crow.get("is_visible"), 1),
                row_version=max(1, int(crow.get("row_version") or 1)),
                created_at=_coerce_dt(crow.get("created_at"), fallback=now) or now,
                updated_at=_coerce_dt(crow.get("updated_at"), fallback=now) or now,
            )
            if await target.get(NewsCategory, old_cid) is None:
                cat.id = old_cid
            target.add(cat)
            await target.flush()
        cat_id_map[old_cid] = int(cat.id)
        stats.news_categories += 1

    for arow in await _fetch_source_rows(source_engine, src_tables, "portal_news", order_by="id"):
        aid = int(arow["id"])
        cid = cat_id_map.get(int(arow["category_id"]))
        if cid is None:
            continue
        raw_cover = arow.get("cover_asset_id")
        cover_id = asset_id_remap.get(int(raw_cover)) if raw_cover is not None else None
        raw_author = arow.get("author_user_id")
        author_uid = user_id_map.get(int(raw_author)) if raw_author is not None else None
        body = str(arow.get("body_markdown") or "")
        if asset_id_remap and body:
            body = _ASSET_LINK_RE.sub(
                lambda m: (
                    f"/api/v1/news/assets/{asset_id_remap.get(int(m.group(1)), m.group(1))}"
                ),
                body,
            )

        art = await target.get(NewsArticle, aid)
        if art is None:
            target.add(
                NewsArticle(
                    id=aid,
                    category_id=cid,
                    title=_norm_str(arow.get("title")),
                    summary=_norm_str(arow.get("summary")),
                    body_markdown=body,
                    cover_asset_id=cover_id,
                    status=_norm_str(arow.get("status")) or "draft",
                    pinned=int(arow.get("pinned") or 0),
                    published_at=_coerce_dt(arow.get("published_at")),
                    author_user_id=author_uid,
                    author_name=_norm_str(arow.get("author_name")),
                    row_version=max(1, int(arow.get("row_version") or 1)),
                    created_at=_coerce_dt(arow.get("created_at"), fallback=now) or now,
                    updated_at=_coerce_dt(arow.get("updated_at"), fallback=now) or now,
                )
            )
        else:
            art.category_id = cid
            art.title = _norm_str(arow.get("title"))
            art.summary = _norm_str(arow.get("summary"))
            art.body_markdown = body
            art.cover_asset_id = cover_id
            art.status = _norm_str(arow.get("status")) or art.status
            art.pinned = int(arow.get("pinned") or 0)
            art.published_at = _coerce_dt(arow.get("published_at"))
            art.author_user_id = author_uid
        stats.news_articles += 1

    for ab in await _fetch_source_rows(source_engine, src_tables, "portal_about"):
        if int(ab.get("id") or 1) != 1:
            continue
        raw_upd = ab.get("updated_by")
        upd_by = user_id_map.get(int(raw_upd)) if raw_upd is not None else None
        page = await target.get(AboutPage, 1)
        if page is None:
            target.add(
                AboutPage(
                    id=1,
                    intro_markdown=str(ab.get("intro_markdown") or ""),
                    org_markdown=str(ab.get("org_markdown") or ""),
                    row_version=max(1, int(ab.get("row_version") or 1)),
                    updated_by=upd_by,
                    updated_at=_coerce_dt(ab.get("updated_at"), fallback=now) or now,
                )
            )
        else:
            page.intro_markdown = str(ab.get("intro_markdown") or "")
            page.org_markdown = str(ab.get("org_markdown") or "")
            page.row_version = max(page.row_version, int(ab.get("row_version") or 1))
            page.updated_by = upd_by
        stats.about_pages += 1

    manual_ids: set[str] = set()
    for mrow in await _fetch_source_rows(source_engine, src_tables, "manuals", order_by="id"):
        mid = _norm_str(mrow["id"])
        raw_upd = mrow.get("updated_by")
        upd_by = user_id_map.get(int(raw_upd)) if raw_upd is not None else None
        manual = await target.get(Manual, mid)
        if manual is None:
            target.add(
                Manual(
                    id=mid,
                    module_code=_norm_str(mrow.get("module_code")),
                    title=_norm_str(mrow.get("title")),
                    kind="api" if mrow.get("kind") == "api" else "guide",
                    markdown=str(mrow.get("markdown") or ""),
                    refs=str(mrow.get("refs") or ""),
                    row_version=max(1, int(mrow.get("row_version") or 1)),
                    updated_by=upd_by,
                    created_at=_coerce_dt(mrow.get("created_at"), fallback=now) or now,
                    updated_at=_coerce_dt(mrow.get("updated_at"), fallback=now) or now,
                )
            )
        else:
            manual.markdown = str(mrow.get("markdown") or "")
            manual.refs = str(mrow.get("refs") or "")
            manual.row_version = max(manual.row_version, int(mrow.get("row_version") or 1))
            manual.updated_by = upd_by
        manual_ids.add(mid)
        stats.manuals += 1

    await target.flush()
    for mv in await _fetch_source_rows(
        source_engine, src_tables, "manual_versions", order_by="id"
    ):
        mid = _norm_str(mv["manual_id"])
        if mid not in manual_ids:
            continue
        ver = max(1, int(mv["version"]))
        exists_mv = await target.scalar(
            select(ManualVersion.id).where(
                ManualVersion.manual_id == mid,
                ManualVersion.version == ver,
            )
        )
        if exists_mv is not None:
            continue
        raw_upd = mv.get("updated_by")
        upd_by = user_id_map.get(int(raw_upd)) if raw_upd is not None else None
        target.add(
            ManualVersion(
                manual_id=mid,
                version=ver,
                title=_norm_str(mv.get("title")),
                module_code=_norm_str(mv.get("module_code")),
                kind="api" if mv.get("kind") == "api" else "guide",
                markdown=str(mv.get("markdown") or ""),
                refs=str(mv.get("refs") or ""),
                updated_by=upd_by,
                created_at=_coerce_dt(mv.get("created_at"), fallback=now) or now,
            )
        )
        stats.manual_versions += 1
    await target.flush()


async def _migrate_interactions_and_audit(
    source_engine: AsyncEngine,
    src_tables: set[str],
    target: AsyncSession,
    *,
    user_id_map: dict[int, int],
    include_demo: bool,
    stats: MigrationStats,
) -> None:
    now = utcnow_naive()
    obj_id_to_ref: dict[int, int] = {}
    for srow in await _fetch_source_rows(
        source_engine, src_tables, "source_objects", order_by="id"
    ):
        if (
            _norm_str(srow.get("source_system")) != "dify"
            or _norm_str(srow.get("source_namespace")) != "portal-live"
            or _norm_str(srow.get("object_type")) != "agent"
        ):
            continue
        ext_id = _norm_str(srow.get("source_object_id"))
        if not ext_id:
            continue
        old_oid = int(srow["id"])
        ref = await target.scalar(
            select(ExternalAppRef).where(
                ExternalAppRef.platform_code == "dify",
                ExternalAppRef.external_id == ext_id,
            )
        )
        if ref is None:
            ref = ExternalAppRef(
                platform_code="dify",
                external_id=ext_id,
                created_at=_coerce_dt(srow.get("created_at"), fallback=now) or now,
            )
            if await target.get(ExternalAppRef, old_oid) is None:
                ref.id = old_oid
            target.add(ref)
            await target.flush()
        obj_id_to_ref[old_oid] = int(ref.id)
        stats.external_app_refs += 1

    for fav in await _fetch_source_rows(source_engine, src_tables, "favorites"):
        uid = user_id_map.get(int(fav["user_id"]))
        ref_id = obj_id_to_ref.get(int(fav["object_ref_id"]))
        if uid is None or ref_id is None:
            continue
        exists_fav = await target.get(UserFavorite, (uid, ref_id))
        if exists_fav is None:
            target.add(
                UserFavorite(
                    user_id=uid,
                    app_ref_id=ref_id,
                    created_at=_coerce_dt(fav.get("created_at"), fallback=now) or now,
                )
            )
            stats.user_favorites += 1

    reads_map: dict[tuple[int, int], datetime | None] = {
        (int(r["notification_id"]), int(r["user_id"])): _coerce_dt(r.get("read_at"))
        for r in await _fetch_source_rows(source_engine, src_tables, "notification_reads")
    }
    for nrow in await _fetch_source_rows(source_engine, src_tables, "notifications", order_by="id"):
        if not include_demo and _norm_str(nrow.get("data_origin")) == "seed":
            continue
        raw_uid = int(nrow["recipient_user_id"])
        uid = user_id_map.get(raw_uid)
        if uid is None:
            continue
        sys_code = _norm_str(nrow.get("source_system")) or "portal"
        ev_id = _norm_str(nrow.get("source_event_id")) or f"v1-{nrow['id']}"
        exists_n = await target.scalar(
            select(Notification.id).where(
                Notification.source_system == sys_code,
                Notification.source_event_id == ev_id,
                Notification.recipient_user_id == uid,
            )
        )
        if exists_n is not None:
            continue
        old_nid = int(nrow["id"])
        read_at = reads_map.get((old_nid, raw_uid))
        created_at = _coerce_dt(nrow.get("received_at"), fallback=now) or now
        obj_ref_raw = nrow.get("object_ref_id")
        target.add(
            Notification(
                source_system=sys_code,
                source_event_id=ev_id,
                recipient_user_id=uid,
                kind=_norm_str(nrow.get("kind")) or "系统公告",
                title=_norm_str(nrow.get("title")) or "已撤回通知",
                description=str(nrow.get("description") or ""),
                object_ref=str(obj_ref_raw) if obj_ref_raw is not None else None,
                business_status=_norm_str(nrow.get("business_status")) or None,
                detail_url=_norm_str(nrow.get("detail_url")) or None,
                occurred_at=_coerce_dt(nrow.get("occurred_at"), fallback=created_at) or created_at,
                read_at=read_at,
                retracted=int(nrow.get("retracted") or 0),
                created_at=created_at,
            )
        )
        stats.notifications += 1

    for arow in await _fetch_source_rows(source_engine, src_tables, "audit_logs", order_by="id"):
        aid = int(arow["id"])
        action_val = _norm_str(arow.get("action")) or "unknown"
        req_id_val = _norm_str(arow.get("request_id")) or "-"
        created_val = _coerce_dt(arow.get("created_at"), fallback=now) or now
        raw_actor = arow.get("actor_user_id")
        actor_uid = user_id_map.get(int(raw_actor)) if raw_actor is not None else None
        actor_name_val = _norm_str(arow.get("actor_name")) or None
        obj_type_val = _norm_str(arow.get("object_type")) or None
        obj_id_val = _norm_str(arow.get("object_id")) or None
        res_val = _norm_str(arow.get("result"))
        if res_val not in ("success", "failed", "denied"):
            res_val = "success"
        existing_audit = await target.scalar(
            select(AuditLog.id).where(
                AuditLog.action == action_val,
                AuditLog.request_id == req_id_val,
                AuditLog.created_at == created_val,
                AuditLog.actor_user_id == actor_uid,
                AuditLog.actor_name == actor_name_val,
                AuditLog.object_type == obj_type_val,
                AuditLog.object_id == obj_id_val,
                AuditLog.result == res_val,
            )
        )
        if existing_audit is not None:
            continue
        detail = _coerce_json(arow.get("detail"), {})
        if not isinstance(detail, dict):
            detail = {"value": detail}
        audit_row = AuditLog(
            actor_user_id=actor_uid,
            actor_name=actor_name_val,
            action=action_val,
            object_type=obj_type_val,
            object_id=obj_id_val,
            result=res_val,
            request_id=req_id_val,
            ip=_norm_str(arow.get("ip")) or None,
            detail=detail,
            created_at=created_val,
        )
        if await target.get(AuditLog, aid) is None:
            audit_row.id = aid
        target.add(audit_row)
        stats.audit_logs += 1
    await target.flush()


async def migrate_v1_to_v2(
    *,
    source_url: str,
    target_url: str,
    assets_dir: Path,
    secret_key: str,
    include_demo: bool = False,
    dry_run: bool = False,
) -> MigrationStats:
    """从旧库只读抽取数据并幂等写入新库与新闻图片卷目录。"""
    src_norm = normalize_async_db_url(source_url)
    dst_norm = normalize_async_db_url(target_url)
    if _redact_db_url(src_norm) == _redact_db_url(dst_norm) and src_norm == dst_norm:
        raise ValueError("source-url 与 target-url 不能指向同一个数据库。")

    cipher = TokenCipher(secret_key)
    stats = MigrationStats(dry_run=dry_run)
    source_engine = create_async_engine(src_norm, pool_pre_ping=True)
    target_engine = create_async_engine(dst_norm, pool_pre_ping=True)

    try:
        src_tables = await _get_source_tables(source_engine)
        await _check_target_ready(target_engine)
        factory = async_sessionmaker(target_engine, class_=AsyncSession, expire_on_commit=False)
        async with factory() as session:
            _, _, user_id_map = await _migrate_org_and_users(
                source_engine,
                src_tables,
                session,
                cipher=cipher,
                include_demo=include_demo,
                stats=stats,
            )
            await _migrate_platforms_and_settings(
                source_engine,
                src_tables,
                session,
                user_id_map=user_id_map,
                stats=stats,
            )
            await _migrate_content_tables(
                source_engine,
                src_tables,
                session,
                assets_dir=assets_dir,
                user_id_map=user_id_map,
                dry_run=dry_run,
                stats=stats,
            )
            await _migrate_interactions_and_audit(
                source_engine,
                src_tables,
                session,
                user_id_map=user_id_map,
                include_demo=include_demo,
                stats=stats,
            )
            if dry_run:
                await session.rollback()
            else:
                await session.commit()
    finally:
        await source_engine.dispose()
        await target_engine.dispose()

    return stats


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AI4S Portal v1 -> v2 只读抽数迁新工具")
    parser.add_argument("--source-url", required=True, help="旧库连接串（仅执行只读 SELECT）")
    parser.add_argument(
        "--target-url",
        default="",
        help="新库连接串（默认读取 .env 中的数据库配置）",
    )
    parser.add_argument(
        "--assets-dir",
        default="",
        help="Docker Volume 新闻图片目录（默认读取 NEWS_ASSETS_DIR）",
    )
    parser.add_argument(
        "--secret-key",
        default="",
        help="新库加密密钥（默认读取 PORTAL_SECRET_KEY）",
    )
    parser.add_argument(
        "--include-demo",
        action="store_true",
        help="同时迁移旧库演示账号与 seed 通知（默认跳过）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="演练模式：校验与统计迁移数量，但不提交写入也不落盘文件",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    settings = get_settings()
    target_url = args.target_url.strip() or settings.async_database_url
    assets_dir = Path(args.assets_dir.strip() or settings.news_assets_dir)
    secret_key = args.secret_key.strip() or settings.portal_secret_key

    stats = asyncio.run(
        migrate_v1_to_v2(
            source_url=args.source_url,
            target_url=target_url,
            assets_dir=assets_dir,
            secret_key=secret_key,
            include_demo=bool(args.include_demo),
            dry_run=bool(args.dry_run),
        )
    )
    print(orjson.dumps(asdict(stats), option=orjson.OPT_INDENT_2).decode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
