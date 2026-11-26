"""数据加工 HTTP 路由。"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from portal.auth.session import AppSettings, CacheRedis, CurrentUser, DBSession
from portal.core.responses import ok_response
from portal.integrations.base import requested_days
from portal.integrations.datahub.service import fetch_catalog, fetch_statistics

router = APIRouter()




@router.get("/api/v1/data/statistics")
async def data_statistics(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    days: int = 30,
    scope: str = "",
) -> Response:
    res = await fetch_statistics(
        session=db,
        user=auth.user,
        scope=scope.strip(),
        days=requested_days(days),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/data/catalog")
async def data_catalog(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    res = await fetch_catalog(
        session=db,
        user=auth.user,
        params=dict(request.query_params),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(res)
