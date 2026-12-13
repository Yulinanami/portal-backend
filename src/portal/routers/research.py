"""科研助手 HTTP 路由。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response

from portal.core.responses import ok_envelope
from portal.schemas.common import ApiResponse
from portal.schemas.research import ResearchOverviewQuery, ResearchOverviewResponse
from portal.services.auth.session import (
    AppSettings,
    BypassCache,
    CacheRedis,
    CurrentUser,
    DBSession,
)
from portal.services.integrations.research import fetch_overview

router = APIRouter(tags=["research"])


@router.get("/api/v1/research/overview", response_model=ApiResponse[ResearchOverviewResponse])
@router.get("/api/v1/dashboard/research", response_model=ApiResponse[ResearchOverviewResponse])
async def research_overview(
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[ResearchOverviewQuery, Query()],
    bypass_cache: BypassCache,
) -> ApiResponse[ResearchOverviewResponse]:
    model_out, meta = await fetch_overview(
        session=db,
        user=auth.user,
        scope=query.scope.strip(),
        days=query.days,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass_cache,
    )
    return ok_envelope(response, model_out, meta=meta)
