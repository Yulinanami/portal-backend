"""平台目录、系统设置（DB + Redis 同步失效）与入口校验服务。"""

from __future__ import annotations

import orjson
from fastapi import HTTPException
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from portal.core.config import Settings, assert_allowed_credential_origin
from portal.core.constants import DEFAULT_MESSAGE_TYPES
from portal.core.redis import RedisHelper
from portal.core.security import assert_version
from portal.database import utcnow_naive
from portal.models import Platform, SystemSetting, User
from portal.schemas.config import (
    FixedEndpointResponse,
    PlatformCardResponse,
    PlatformEndpointsMapResponse,
    PlatformFeatureResponse,
    PortalUrlsMapResponse,
    SettingsResponse,
    SettingsUpdate,
)
from portal.services.auth.service import write_audit_log

CONFIG_SNAPSHOT_KEY = "portal:config:snapshot"
CONFIG_SNAPSHOT_TTL = 300

FRONTEND_KEY_TO_DB_CODE = {
    "assistant": "research",
    "data": "data",
    "compute": "compute",
    "agent": "agent",
}
DB_CODE_TO_FRONTEND_KEY = {v: k for k, v in FRONTEND_KEY_TO_DB_CODE.items()}


async def build_config_and_platforms(
    session: AsyncSession,
    settings: Settings,
    redis_helper: RedisHelper,
    *,
    bypass_cache: bool = False,
) -> tuple[SettingsResponse, list[PlatformCardResponse]]:
    """加载系统配置与已启用平台卡片，并通过 Redis 共享快照避免并发重复查库。"""
    if not bypass_cache:
        try:
            cached = await redis_helper.get_json(CONFIG_SNAPSHOT_KEY)
            if isinstance(cached, dict) and "config" in cached and "items" in cached:
                return (
                    SettingsResponse.model_validate(cached["config"]),
                    [PlatformCardResponse.model_validate(item) for item in cached["items"]],
                )
        except (RedisError, ValueError):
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
        FixedEndpointResponse(
            id="model",
            name="模型服务",
            editable=True,
            base=endpoints["model"],
            auth="OIDC",
            state=_state_label(endpoints["model"]),
        ),
        FixedEndpointResponse(
            id="agent",
            name="智能体平台",
            editable=True,
            base=endpoints["agent"],
            auth="OIDC + 会话桥",
            state=_state_label(endpoints["agent"]),
        ),
        FixedEndpointResponse(
            id="compute",
            name="算力平台",
            editable=True,
            base=endpoints["compute"],
            auth="OIDC",
            state=_state_label(endpoints["compute"]),
        ),
        FixedEndpointResponse(
            id="bridge",
            name="院 OIDC 桥",
            editable=True,
            base=endpoints["bridge"],
            auth="OIDC",
            state=_state_label(endpoints["bridge"]),
        ),
    ]

    urls_map: dict[str, str] = {}
    features_map: dict[str, dict[str, str]] = {}
    card_items: list[PlatformCardResponse] = []

    url_fallbacks = {
        "assistant": settings.research_base.strip(),
        "data": settings.effective_datahub_base,
    }

    for p in platforms:
        if p.code not in ("research", "data", "compute", "agent"):
            continue
        fk = DB_CODE_TO_FRONTEND_KEY.get(p.code, p.code)
        eff_url = (p.entry_url or "").strip() or url_fallbacks.get(fk, "")
        urls_map[fk] = eff_url
        features_map[fk] = {f.name: (f.entry_url or "") for f in p.features}
        if not p.enabled:
            continue
        card_items.append(
            PlatformCardResponse(
                id=fk,
                slug=p.slug,
                name=p.name,
                short=p.short_name,
                color=p.color,
                summary=p.summary,
                ref=p.ref_label,
                state=p.state,
                url=eff_url,
                features=[
                    PlatformFeatureResponse(
                        name=f.name,
                        description=f.description,
                        ref=f.ref_label,
                        url=f.entry_url or "",
                    )
                    for f in p.features
                    if f.enabled
                ],
            )
        )

    config_data = SettingsResponse(
        urls=PortalUrlsMapResponse(
            assistant=urls_map.get("assistant", ""),
            data=urls_map.get("data", ""),
            compute=urls_map.get("compute", ""),
            agent=urls_map.get("agent", ""),
        ),
        features=features_map,
        endpoints=PlatformEndpointsMapResponse(
            model=endpoints["model"],
            agent=endpoints["agent"],
            compute=endpoints["compute"],
            bridge=endpoints["bridge"],
        ),
        message_types=list(sys_row.message_types or DEFAULT_MESSAGE_TYPES),
        fixed=fixed,
        row_version=int(sys_row.row_version),
        library_revision=int(sys_row.manual_library_version),
    )
    try:
        snapshot = orjson.loads(
            orjson.dumps(
                {
                    "config": config_data.model_dump(),
                    "items": [card.model_dump() for card in card_items],
                }
            )
        )
        await redis_helper.set_json(
            CONFIG_SNAPSHOT_KEY,
            snapshot,
            ttl_seconds=CONFIG_SNAPSHOT_TTL,
        )
    except RedisError:
        pass
    return config_data, card_items


async def save_admin_settings(
    session: AsyncSession,
    *,
    actor: User,
    payload: SettingsUpdate,
    expected_version: int | None,
    request_id: str,
    client_ip: str,
    settings: Settings,
    redis_helper: RedisHelper,
) -> SettingsResponse:
    """更新外部接入端点与子平台入口并清理配置快照与 OIDC 缓存。"""
    stmt = select(SystemSetting).where(SystemSetting.id == 1).with_for_update()
    sys_row = await session.scalar(stmt)
    if sys_row is None:
        raise HTTPException(503, "门户配置尚未初始化。")
    assert_version(sys_row.row_version, expected_version)

    now = utcnow_naive()
    normalized_endpoints: dict[str, str] = {}
    for code in ("model", "agent", "compute", "bridge"):
        clean_ep: str = getattr(payload.endpoints, code)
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
        clean_u: str | None = getattr(payload.urls, fk) or None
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
