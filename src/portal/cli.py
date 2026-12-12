"""幂等初始化与运维引导 CLI（替代原 bootstrap.py 与启动 DDL）。"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.auth.sso_platforms import resolve_effective_issuer
from portal.core.config import Settings, get_settings
from portal.core.constants import (
    DEFAULT_MESSAGE_TYPES,
    DEFAULT_NEWS_CATEGORIES,
    DEFAULT_PLATFORMS,
)
from portal.core.crypto import hash_password, verify_and_update_password
from portal.core.db import (
    dispose_db_engine,
    get_session_factory,
    init_db_engine,
    utcnow_naive,
)
from portal.core.logging import configure_logging
from portal.db.models import (
    AboutPage,
    AuditLog,
    NewsCategory,
    Platform,
    PlatformFeature,
    SystemSetting,
    User,
    UserAuthIdentity,
)
from portal.modules.about.defaults import DEFAULT_INTRO, DEFAULT_ORG


def _initial_platform_urls(code: str, settings: Settings) -> tuple[str, str | None]:
    if code == "research":
        entry = settings.research_base.strip().rstrip("/")
        return entry, entry or None
    if code == "data":
        entry = settings.effective_datahub_base
        return entry, entry or None
    if code == "compute":
        return settings.effective_aistation_base, None
    if code == "agent":
        return settings.dify_base.strip().rstrip("/"), None
    if code == "model":
        return settings.newapi_base.strip().rstrip("/"), None
    if code == "bridge":
        return settings.oidc_issuer.strip().rstrip("/"), None
    return "", None


async def _ensure_platforms(session: AsyncSession, settings: Settings) -> int:
    created = 0
    for item in DEFAULT_PLATFORMS:
        base_url, entry_url = _initial_platform_urls(item["code"], settings)
        existing = await session.scalar(
            select(Platform).where(Platform.code == item["code"])
        )
        if existing is None:
            existing = Platform(
                code=item["code"],
                slug=item["slug"],
                name=item["name"],
                short_name=item["short_name"],
                color=item["color"],
                summary=item["summary"],
                ref_label=item["ref_label"],
                state="connected" if base_url else item["state"],
                enabled=item["enabled"],
                base_url=base_url,
                entry_url=entry_url,
                auth_label=item["auth_label"],
                sort_order=item["sort_order"],
            )
            session.add(existing)
            await session.flush()
            created += 1

        for idx, feat in enumerate(item["features"], start=1):
            feat_exists = await session.scalar(
                select(PlatformFeature.id).where(
                    PlatformFeature.platform_id == existing.id,
                    PlatformFeature.feature_code == feat["feature_code"],
                )
            )
            if feat_exists is None:
                session.add(
                    PlatformFeature(
                        platform_id=existing.id,
                        feature_code=feat["feature_code"],
                        name=feat["name"],
                        description=feat["description"],
                        ref_label=feat["ref_label"],
                        entry_url=None,
                        enabled=1,
                        sort_order=idx * 10,
                    )
                )
    return created


async def _ensure_system_settings(session: AsyncSession) -> bool:
    existing = await session.get(SystemSetting, 1)
    if existing is not None:
        return False
    session.add(
        SystemSetting(
            id=1,
            message_types=list(DEFAULT_MESSAGE_TYPES),
            manual_library_version=1,
            row_version=1,
        )
    )
    return True


async def _ensure_news_categories(session: AsyncSession) -> int:
    created = 0
    for code, name, sort_order in DEFAULT_NEWS_CATEGORIES:
        exists = await session.scalar(
            select(NewsCategory.id).where(NewsCategory.code == code)
        )
        if exists is None:
            session.add(
                NewsCategory(
                    code=code,
                    name=name,
                    sort_order=sort_order,
                    is_visible=1,
                    row_version=1,
                )
            )
            created += 1
    return created


async def _ensure_about_page(session: AsyncSession) -> bool:
    existing = await session.get(AboutPage, 1)
    if existing is not None:
        return False
    session.add(
        AboutPage(
            id=1,
            intro_markdown=DEFAULT_INTRO,
            org_markdown=DEFAULT_ORG,
            row_version=1,
        )
    )
    return True


async def _ensure_bootstrap_sso_admin(session: AsyncSession, settings: Settings) -> bool:
    """当尚无可用外部认证管理员时，按 PORTAL_BOOTSTRAP_ADMIN 预登记或提升。"""
    code = settings.portal_bootstrap_admin.strip()
    if not code:
        return False
    issuer = await resolve_effective_issuer(session, settings)
    ext_stmt = (
        select(User.id)
        .join(UserAuthIdentity, UserAuthIdentity.user_id == User.id)
        .where(
            User.role_code.in_(("admin", "super_admin")),
            User.status == "active",
            UserAuthIdentity.auth_type == settings.auth_mode,
            UserAuthIdentity.subject.is_not(None),
        )
    )
    if issuer:
        ext_stmt = ext_stmt.where(UserAuthIdentity.issuer == issuer)
    if await session.scalar(ext_stmt.limit(1)) is not None:
        return False

    user = await session.scalar(select(User).where(User.employee_no == code))
    if user is not None:
        if user.status != "active" and not settings.portal_bootstrap_reactivate:
            print(
                f"门户管理员引导：工号 {code} 已停用，未自动启用；如需恢复请设置 "
                "PORTAL_BOOTSTRAP_REACTIVATE=1。",
                file=sys.stderr,
            )
            return False
        local_id = await session.scalar(
            select(UserAuthIdentity.id).where(
                UserAuthIdentity.user_id == user.id,
                UserAuthIdentity.auth_type == "local_password",
            )
        )
        if local_id is not None:
            print(
                f"门户管理员引导：工号 {code} 属于本地密码账号，出于安全隔离未合并。",
                file=sys.stderr,
            )
            return False
        before = {"role": user.role_code, "status": user.status}
        user.role_code = "admin" if user.role_code != "super_admin" else "super_admin"
        user.status = "active"
        user.authz_revision += 1
        user.row_version += 1
        await session.flush()
        detail: dict[str, Any] = {
            "employee_no": code,
            "before": before,
            "after": {"role": user.role_code, "status": "active"},
        }
    else:
        user = User(
            employee_no=code,
            name=code,
            role_code="admin",
            status="active",
        )
        session.add(user)
        await session.flush()
        detail = {"employee_no": code, "after": {"role": "admin", "status": "active"}}

    session.add(
        AuditLog(
            actor_user_id=None,
            actor_name="system:bootstrap",
            action="admin.bootstrap",
            object_type="person",
            object_id=str(user.id),
            result="success",
            request_id="bootstrap",
            detail=detail,
        )
    )
    return True


async def _ensure_local_password_admin(session: AsyncSession, settings: Settings) -> bool:
    """按环境变量维护唯一的本地密码超级管理员，账号改名时原地复用，绝不污染外部 SSO 账号。"""
    username = settings.portal_admin_username.strip()
    password = settings.portal_admin_password
    if not username or not password:
        return False

    identity = await session.scalar(
        select(UserAuthIdentity).where(
            UserAuthIdentity.auth_type == "local_password",
            UserAuthIdentity.username == username,
        )
    )
    if identity is None:
        identity = await session.scalar(
            select(UserAuthIdentity)
            .join(User, User.id == UserAuthIdentity.user_id)
            .where(
                UserAuthIdentity.auth_type == "local_password",
                User.role_code == "super_admin",
            )
            .order_by(User.id)
        )

    if identity is not None:
        user = await session.get(User, identity.user_id)
        assert user is not None
        ok, _ = verify_and_update_password(password, identity.password_hash)
        if (
            ok
            and identity.username == username
            and user.role_code == "super_admin"
            and user.status == "active"
        ):
            return False
        identity.username = username
        identity.password_hash = hash_password(password)
        identity.is_verified = 1
        if user.role_code != "super_admin":
            user.role_code = "super_admin"
            user.authz_revision += 1
        if user.status != "active":
            user.status = "active"
            user.authz_revision += 1
        user.row_version += 1
        await session.flush()
    else:
        user = User(
            employee_no=None,
            name="管理员",
            email=None,
            role_code="super_admin",
            status="active",
        )
        session.add(user)
        await session.flush()
        session.add(
            UserAuthIdentity(
                user_id=user.id,
                auth_type="local_password",
                username=username,
                password_hash=hash_password(password),
                is_verified=1,
            )
        )
        await session.flush()

    session.add(
        AuditLog(
            actor_user_id=None,
            actor_name="system:bootstrap",
            action="admin.password_bootstrap",
            object_type="person",
            object_id=str(user.id),
            result="success",
            request_id="bootstrap",
            detail={"username": username, "role": "super_admin"},
        )
    )
    return True


async def _ensure_super_admin(session: AsyncSession, settings: Settings) -> bool:
    """若全库尚无 super_admin，优先将引导的本地管理员提升为 super_admin。"""
    existing_count = await session.scalar(
        select(func.count(User.id)).where(User.role_code == "super_admin")
    )
    if existing_count and int(existing_count) > 0:
        return False

    username = settings.portal_admin_username.strip()
    target: User | None = None
    if username:
        target = await session.scalar(
            select(User)
            .join(UserAuthIdentity, UserAuthIdentity.user_id == User.id)
            .where(
                User.status == "active",
                User.role_code == "admin",
                UserAuthIdentity.auth_type == "local_password",
                UserAuthIdentity.username == username,
            )
        )
    if target is None and settings.portal_bootstrap_admin.strip():
        target = await session.scalar(
            select(User).where(
                User.status == "active",
                User.role_code == "admin",
                User.employee_no == settings.portal_bootstrap_admin.strip(),
            )
        )
    if target is None:
        return False

    target.role_code = "super_admin"
    target.authz_revision += 1
    target.row_version += 1
    target.updated_at = utcnow_naive()
    return True


async def run_bootstrap(session: AsyncSession, settings: Settings) -> dict[str, Any]:
    """幂等写入默认基础数据与引导管理员。"""
    summary = {
        "platforms_created": await _ensure_platforms(session, settings),
        "settings_created": await _ensure_system_settings(session),
        "news_categories_created": await _ensure_news_categories(session),
        "about_created": await _ensure_about_page(session),
        "sso_admin_bootstrapped": await _ensure_bootstrap_sso_admin(session, settings),
        "local_admin_bootstrapped": await _ensure_local_password_admin(session, settings),
        "super_admin_promoted": False,
    }
    await session.flush()
    summary["super_admin_promoted"] = await _ensure_super_admin(session, settings)
    await session.commit()
    return summary


async def _cli_bootstrap() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, app_env=settings.app_env)
    init_db_engine(settings)
    try:
        factory = get_session_factory()
        async with factory() as session:
            summary = await run_bootstrap(session, settings)
        structlog.get_logger("portal.cli").info("bootstrap_completed", **summary)
    finally:
        await dispose_db_engine()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="portal-cli", description="AI4S 统一门户运维命令行")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", aliases=["bootstrap"], help="幂等初始化默认配置与引导管理员")

    args = parser.parse_args(argv)
    if args.command in ("init", "bootstrap"):
        asyncio.run(_cli_bootstrap())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
