"""数据加工 HTTP 路由。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from portal.core.responses import ok_envelope
from portal.schemas.common import ApiResponse
from portal.schemas.datahub import (
    DataCatalogQuery,
    DataCatalogResponse,
    DataStatisticsQuery,
    DataStatisticsResponse,
)
from portal.services.auth.session import AppSettings, CacheRedis, CurrentUser, DBSession
from portal.services.integrations.base import requested_days
from portal.services.integrations.datahub import fetch_catalog, fetch_statistics

router = APIRouter()


@router.get("/api/v1/data/statistics", response_model=ApiResponse[DataStatisticsResponse])
async def data_statistics(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[DataStatisticsQuery, Query()],
) -> ApiResponse[DataStatisticsResponse]:
    model_out, meta = await fetch_statistics(
        session=db,
        user=auth.user,
        scope=query.scope.strip(),
        days=requested_days(query.days),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/v1/data/catalog", response_model=ApiResponse[DataCatalogResponse])
async def data_catalog(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[DataCatalogQuery, Query()],
) -> ApiResponse[DataCatalogResponse]:
    model_out = await fetch_catalog(
        session=db,
        user=auth.user,
        query=query,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out)
