"""Redis 滑动会话管理、CSRF/Origin 防护与 FastAPI 鉴权依赖。"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import Annotated, Any

import structlog
from fastapi import Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.config import Settings, get_settings
from portal.core.crypto import sha256_hex
from portal.core.limiter import extract_client_ip
from portal.core.redis import RedisHelper, get_redis
from portal.core.security import check_csrf, check_origin
from portal.database import get_db, release_readonly_session
from portal.models import User
from portal.schemas.auth import PersonResponse
from portal.schemas.common import BlankFalse, PublicContextResponse
from portal.services.auth.service import load_user_bundle
from portal.services.auth.sso_platforms import resolve_effective_issuer

SESSION_COOKIE = "portal_session"
ADMIN_CSRF_COOKIE = "portal_admin_csrf"
_logger = structlog.get_logger("portal.auth")


def session_redis_key(raw_token: str) -> str:
    return f"portal:sess:{sha256_hex(raw_token)}"


async def create_portal_session(
    redis_helper: RedisHelper,
    *,
    user: User,
    settings: Settings,
) -> tuple[str, dict[str, Any]]:
    raw_token = secrets.token_urlsafe(32)
    payload: dict[str, Any] = {
        "user_id": int(user.id),
        "authz_revision": int(user.authz_revision),
        "csrf_token": secrets.token_urlsafe(32),
        "created_at": int(time.time()),
    }
    ttl = min(settings.session_idle_seconds, settings.session_max_age_seconds)
    await redis_helper.set_json(session_redis_key(raw_token), payload, ttl_seconds=ttl)
    return raw_token, payload


async def revoke_portal_session(redis_helper: RedisHelper, raw_token: str | None) -> None:
    if not raw_token:
        return
    await redis_helper.delete(session_redis_key(raw_token))


@dataclass(slots=True)
class AuthContext:
    user: User
    person: PersonResponse
    session: dict[str, Any]
    token_hash: str
    client_ip: str


async def _resolve_auth_context(
    request: Request,
    db: AsyncSession,
    redis_helper: RedisHelper,
    settings: Settings,
) -> AuthContext:
    raw_token = request.cookies.get(SESSION_COOKIE, "")
    if not raw_token:
        raise HTTPException(401, "请先登录门户。")

    key = session_redis_key(raw_token)
    sess = await redis_helper.get_json(key)
    if not isinstance(sess, dict):
        raise HTTPException(401, "门户会话已过期，请重新登录。")

    now_ts = int(time.time())
    created_at = int(sess.get("created_at") or 0)
    max_remaining = created_at + settings.session_max_age_seconds - now_ts
    if max_remaining <= 0:
        await redis_helper.delete(key)
        raise HTTPException(401, "门户会话已达到最长有效期，请重新登录。")

    user_id = int(sess.get("user_id") or 0)
    effective_issuer = await resolve_effective_issuer(db, settings)
    bundle = await load_user_bundle(
        db,
        user_id,
        expected_issuer=effective_issuer,
    )
    if bundle is None:
        await redis_helper.delete(key)
        raise HTTPException(401, "账号不存在或已失效，请重新登录。")

    user, person = bundle
    if user.status != "active" or int(user.authz_revision) != int(sess.get("authz_revision") or -1):
        await redis_helper.delete(key)
        _logger.warning(
            "session_revoked",
            user_id=int(user.id),
            user_status=user.status,
            reason="status_or_revision_changed",
        )
        raise HTTPException(401, "账号状态或权限已变化，请重新登录。")

    next_ttl = max(1, min(settings.session_idle_seconds, max_remaining))
    await redis_helper.client.expire(key, next_ttl)
    await release_readonly_session(db)

    structlog.contextvars.bind_contextvars(user_id=int(user.id), role=user.role_code)

    return AuthContext(
        user=user,
        person=person,
        session=sess,
        token_hash=sha256_hex(raw_token),
        client_ip=extract_client_ip(request),
    )


async def get_redis_helper() -> RedisHelper:
    return RedisHelper(get_redis())


async def get_optional_auth_context(
    request: Request,
    db: AsyncSession = Depends(get_db),
    redis_helper: RedisHelper = Depends(get_redis_helper),
    settings: Settings = Depends(get_settings),
) -> AuthContext | None:
    if not request.cookies.get(SESSION_COOKIE):
        return None
    try:
        return await _resolve_auth_context(request, db, redis_helper, settings)
    except HTTPException:
        return None


async def require_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
    redis_helper: RedisHelper = Depends(get_redis_helper),
    settings: Settings = Depends(get_settings),
) -> AuthContext:
    return await _resolve_auth_context(request, db, redis_helper, settings)


async def require_write_user(
    request: Request,
    ctx: AuthContext = Depends(require_user),
) -> AuthContext:
    check_origin(request)
    check_csrf(request, str(ctx.session.get("csrf_token") or ""))
    return ctx


async def require_admin(
    ctx: AuthContext = Depends(require_user),
) -> AuthContext:
    if ctx.user.role_code not in ("admin", "super_admin"):
        raise HTTPException(403, "仅管理员可以执行此操作。")
    return ctx


async def require_write_admin(
    request: Request,
    ctx: AuthContext = Depends(require_admin),
) -> AuthContext:
    check_origin(request)
    check_csrf(request, str(ctx.session.get("csrf_token") or ""))
    return ctx


async def require_super_admin(
    ctx: AuthContext = Depends(require_user),
) -> AuthContext:
    if ctx.user.role_code != "super_admin":
        raise HTTPException(403, "仅超级管理员可以执行此操作。")
    return ctx


def public_context(auth: AuthContext | None) -> PublicContextResponse:
    """公开页面的上下文档位：未登录给只读占位，管理员附带 CSRF 令牌。"""
    if auth is None:
        return PublicContextResponse(signed_in=False, can_edit=False, csrf_token="")
    is_admin = auth.user.role_code in ("admin", "super_admin")
    return PublicContextResponse(
        signed_in=True,
        can_edit=is_admin,
        csrf_token=str(auth.session.get("csrf_token") or "") if is_admin else "",
    )


def get_bypass_cache(refresh: Annotated[bool, BlankFalse, Query()] = False) -> bool:
    """FastAPI 依赖：解析强制刷新缓存参数 `refresh`。"""
    return refresh


CurrentUser = Annotated[AuthContext, Depends(require_user)]
CurrentWriteUser = Annotated[AuthContext, Depends(require_write_user)]
CurrentAdmin = Annotated[AuthContext, Depends(require_admin)]
CurrentWriteAdmin = Annotated[AuthContext, Depends(require_write_admin)]
CurrentSuperAdmin = Annotated[AuthContext, Depends(require_super_admin)]
OptionalAuth = Annotated[AuthContext | None, Depends(get_optional_auth_context)]
DBSession = Annotated[AsyncSession, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_settings)]
CacheRedis = Annotated[RedisHelper, Depends(get_redis_helper)]
BypassCache = Annotated[bool, Depends(get_bypass_cache)]
