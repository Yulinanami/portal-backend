"""平台列表与管理员系统配置路由。"""

from __future__ import annotations

from fastapi import APIRouter, Response

from portal.core.responses import current_request_id, ok_envelope
from portal.core.security import ExpectedVersion
from portal.schemas.common import ApiResponse
from portal.schemas.config import PlatformsResponse, SettingsResponse, SettingsUpdate
from portal.services.auth.session import (
    AppSettings,
    BypassCache,
    CacheRedis,
    CurrentAdmin,
    CurrentUser,
    CurrentWriteAdmin,
    DBSession,
)
from portal.services.config import build_config_and_platforms, save_admin_settings

router = APIRouter(tags=["config"])


@router.get("/api/v1/platforms", response_model=ApiResponse[PlatformsResponse])
async def get_platforms(
    response: Response,
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    bypass_cache: BypassCache,
) -> ApiResponse[PlatformsResponse]:
    config_data, items = await build_config_and_platforms(
        db,
        settings,
        redis_helper,
        bypass_cache=bypass_cache,
    )
    return ok_envelope(response, PlatformsResponse(items=items, config=config_data))


@router.get("/api/v1/admin/settings", response_model=ApiResponse[SettingsResponse])
async def get_admin_settings(
    response: Response,
    _auth: CurrentAdmin,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    bypass_cache: BypassCache,
) -> ApiResponse[SettingsResponse]:
    config_data, _ = await build_config_and_platforms(
        db,
        settings,
        redis_helper,
        bypass_cache=bypass_cache,
    )
    return ok_envelope(response, config_data)


@router.put("/api/v1/admin/settings", response_model=ApiResponse[SettingsResponse])
async def update_admin_settings(
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    payload: SettingsUpdate,
    expected: ExpectedVersion,
) -> ApiResponse[SettingsResponse]:
    updated = await save_admin_settings(
        db,
        actor=auth.user,
        payload=payload,
        expected_version=expected,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
        settings=settings,
        redis_helper=redis_helper,
    )
    return ok_envelope(response, updated)
