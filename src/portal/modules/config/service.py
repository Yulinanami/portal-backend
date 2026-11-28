"""平台目录、系统设置（DB + Redis 同步失效）与入口校验。"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from portal.auth.service import write_audit_log
from portal.core.config import Settings, assert_allowed_credential_origin
from portal.core.constants import DEFAULT_MESSAGE_TYPES
from portal.core.db import utcnow_naive
from portal.core.redis import RedisHelper
from portal.core.security import assert_version
from portal.db.models import Platform, SystemSetting, User

CONFIG_SNAPSHOT_KEY = "portal:config:snapshot"
CONFIG_SNAPSHOT_TTL = 300

FRONTEND_KEY_TO_DB_CODE = {
    "assistant": "research",
    "data": "data",
    "compute": "compute",
    "agent": "agent",
}
DB_CODE_TO_FRONTEND_KEY = {v: k for k, v in FRONTEND_KEY_TO_DB_CODE.items()}


def validate_http_endpoint(value: Any, *, field_label: str = "入口") -> str | None:
    if not isinstance(value, str) or len(value) > 2048:
        raise HTTPException(422, f"{field_label}地址不正确。")
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError as exc:
        raise HTTPException(422, f"{field_label}必须是完整 HTTP/HTTPS 地址。") from exc
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or re.search(r"[\x00-\x20\x7f]", cleaned)
    ):
        raise HTTPException(422, f"{field_label}必须是完整 HTTP/HTTPS 地址。")
    return cleaned


async def build_config_and_platforms(
    session: AsyncSession,
    settings: Settings,
    redis_helper: RedisHelper,
    *,
    bypass_cache: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """加载系统配置与已启用平台卡片，并通过 Redis 共享快照避免并发重复查库。"""
    if not bypass_cache:
        try:
            cached = await redis_helper.get_json(CONFIG_SNAPSHOT_KEY)
            if isinstance(cached, dict) and "config" in cached and "items" in cached:
                return dict(cached["config"]), list(cached["items"])
        except RedisError:
            pass

    sys_row = await session.get(SystemSetting, 1)
    if sys_row is None:
        raise HTTPException(503, "门户配置尚未初始化。")

    platforms = list(
        (
            await session.scalars(
                select(Platform)
                .options(selectinload(Platform.features))
                .order_by(Platform.sort_order.asc(), Platform.id.asc())
            )
        ).all()
    )
    if not platforms:
        raise HTTPException(503, "平台入口尚未初始化。")

    by_code = {p.code: p for p in platforms}

    env_endpoints = {
        "model": settings.newapi_base.strip().rstrip("/"),
        "agent": settings.dify_base.strip().rstrip("/"),
        "compute": settings.effective_aistation_base,
        "bridge": settings.oidc_issuer.strip().rstrip("/"),
    }
    endpoints: dict[str, str] = {}
    for code, fallback in env_endpoints.items():
        row = by_code.get(code)
        endpoints[code] = (
            row.base_url.strip() if row is not None and row.base_url.strip() else fallback
        )

    def _state_label(val: str) -> str:
        return "已配置" if val.strip() else "未配置"

    fixed = [
        {
            "id": "model",
            "name": "模型服务",
            "editable": True,
            "base": endpoints["model"],
            "auth": "OIDC",
            "state": _state_label(endpoints["model"]),
        },
        {
            "id": "agent",
            "name": "智能体平台",
            "editable": True,
            "base": endpoints["agent"],
            "auth": "OIDC + 会话桥",
            "state": _state_label(endpoints["agent"]),
        },
        {
            "id": "compute",
            "name": "算力平台",
            "editable": True,
            "base": endpoints["compute"],
            "auth": "OIDC",
            "state": _state_label(endpoints["compute"]),
        },
        {
            "id": "bridge",
            "name": "院 OIDC 桥",
            "editable": True,
            "base": endpoints["bridge"],
            "auth": "OIDC",
            "state": _state_label(endpoints["bridge"]),
        },
    ]

    urls: dict[str, str] = {}
    features_map: dict[str, dict[str, str]] = {}
    card_items: list[dict[str, Any]] = []

    url_fallbacks = {
        "assistant": settings.research_base.strip(),
        "data": settings.effective_datahub_base,
    }

    for p in platforms:
        if p.code not in ("research", "data", "compute", "agent"):
            continue
        fk = DB_CODE_TO_FRONTEND_KEY.get(p.code, p.code)
        eff_url = (p.entry_url or "").strip() or url_fallbacks.get(fk, "")
        urls[fk] = eff_url
        features_map[fk] = {f.name: (f.entry_url or "") for f in p.features}
        if not p.enabled:
            continue
        card_items.append(
            {
                "id": fk,
                "slug": p.slug,
                "name": p.name,
                "short": p.short_name,
                "color": p.color,
                "summary": p.summary,
                "ref": p.ref_label,
                "state": p.state,
                "url": eff_url,
                "features": [
                    {
                        "name": f.name,
                        "description": f.description,
                        "ref": f.ref_label,
                        "url": f.entry_url or "",
                    }
                    for f in p.features
                    if f.enabled
                ],
            }
        )

    config_data: dict[str, Any] = {
        "urls": urls,
        "features": features_map,
        "endpoints": endpoints,
        "message_types": list(sys_row.message_types or DEFAULT_MESSAGE_TYPES),
        "fixed": fixed,
        "row_version": int(sys_row.row_version),
        "library_revision": int(sys_row.manual_library_version),
    }
    try:
        await redis_helper.set_json(
            CONFIG_SNAPSHOT_KEY,
            {"config": config_data, "items": card_items},
            ttl_seconds=CONFIG_SNAPSHOT_TTL,
        )
    except RedisError:
        pass
    return config_data, card_items


async def save_admin_settings(
    session: AsyncSession,
    *,
    actor: User,
    data: dict[str, Any],
    expected_version: int | None,
    request_id: str,
    client_ip: str,
    settings: Settings,
    redis_helper: RedisHelper,
) -> dict[str, Any]:
    use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
    stmt = select(SystemSetting).where(SystemSetting.id == 1)
    if use_for_update:
        stmt = stmt.with_for_update()
    sys_row = await session.scalar(stmt)
    if sys_row is None:
        raise HTTPException(503, "门户配置尚未初始化。")
    assert_version(sys_row.row_version, expected_version)

    endpoints_in = data.get("endpoints")
    if not isinstance(endpoints_in, dict):
        raise HTTPException(422, "入口配置不完整。")
    urls_in = data.get("urls")
    if not isinstance(urls_in, dict) or "assistant" not in urls_in or "data" not in urls_in:
        raise HTTPException(422, "门户入口配置不完整。")

    now = utcnow_naive()
    normalized_endpoints: dict[str, str] = {}
    for code in ("model", "agent", "compute", "bridge"):
        if code not in endpoints_in:
            raise HTTPException(422, "入口配置不完整。")
        clean_ep = validate_http_endpoint(endpoints_in[code]) or ""
        if clean_ep:
            assert_allowed_credential_origin(
                clean_ep,
                platform_code=code,
                settings=settings,
                label=f"{code} 入口地址",
                status_code=422,
            )
        normalized_endpoints[code] = clean_ep
        p_row = await session.scalar(select(Platform).where(Platform.code == code))
        if p_row is None:
            raise HTTPException(503, "平台入口尚未初始化。")
        p_row.base_url = clean_ep
        p_row.state = "connected" if clean_ep else "not_connected"
        p_row.row_version += 1
        p_row.updated_by = actor.id
        p_row.updated_at = now

    normalized_urls: dict[str, str] = {}
    for fk in ("assistant", "data"):
        db_code = FRONTEND_KEY_TO_DB_CODE[fk]
        clean_u = validate_http_endpoint(urls_in[fk])
        if clean_u:
            assert_allowed_credential_origin(
                clean_u,
                platform_code=db_code,
                settings=settings,
                label=f"{fk} 入口地址",
                status_code=422,
            )
        normalized_urls[fk] = clean_u or ""
        p_row = await session.scalar(select(Platform).where(Platform.code == db_code))
        if p_row is None:
            raise HTTPException(503, "门户入口尚未初始化。")
        p_row.entry_url = clean_u
        if clean_u:
            p_row.base_url = clean_u
        p_row.row_version += 1
        p_row.updated_by = actor.id
        p_row.updated_at = now

    sys_row.row_version += 1
    sys_row.updated_by = actor.id
    sys_row.updated_at = now

    await write_audit_log(
        session,
        actor_user_id=actor.id,
        actor_name=actor.name,
        action="settings.update",
        object_type="settings",
        object_id=1,
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail={"endpoints": normalized_endpoints, "urls": normalized_urls},
    )
    await session.commit()

    await redis_helper.delete(CONFIG_SNAPSHOT_KEY)
    await redis_helper.delete_prefix("portal:oidc:")

    config_data, _ = await build_config_and_platforms(
        session,
        settings,
        redis_helper,
        bypass_cache=True,
    )
    return config_data
