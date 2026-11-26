"""平台列表与管理员系统配置路由。"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from portal.auth.session import (
    AppSettings,
    CacheRedis,
    CurrentAdmin,
    CurrentUser,
    CurrentWriteAdmin,
    DBSession,
)
from portal.core.responses import current_request_id, ok_response
from portal.core.security import parse_if_match
from portal.modules.config.schemas import SettingsIn
from portal.modules.config.service import build_config_and_platforms, save_admin_settings

router = APIRouter()


@router.get("/api/v1/platforms")
async def get_platforms(
    request: Request,
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    bypass = bool(getattr(request.state, "bypass_cache", False))
    config_data, items = await build_config_and_platforms(
        db,
        settings,
        redis_helper,
        bypass_cache=bypass,
    )
    return ok_response({"items": items, "config": config_data})


@router.get("/api/v1/admin/settings")
async def get_admin_settings(
    request: Request,
    _auth: CurrentAdmin,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    bypass = bool(getattr(request.state, "bypass_cache", False))
    config_data, _ = await build_config_and_platforms(
        db,
        settings,
        redis_helper,
        bypass_cache=bypass,
    )
    return ok_response(config_data)


@router.put("/api/v1/admin/settings")
async def update_admin_settings(
    request: Request,
    auth: CurrentWriteAdmin,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    payload: SettingsIn,
) -> Response:
    expected = parse_if_match(request)
    updated = await save_admin_settings(
        db,
        actor=auth.user,
        data=payload.model_dump(),
        expected_version=expected,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
        settings=settings,
        redis_helper=redis_helper,
    )
    return ok_response(updated)
