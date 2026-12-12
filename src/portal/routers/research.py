"""科研助手 HTTP 路由。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from portal.core.responses import ok_envelope
from portal.schemas.common import ApiResponse
from portal.schemas.research import ResearchOverviewQuery, ResearchOverviewResponse
from portal.services.auth.session import AppSettings, CacheRedis, CurrentUser, DBSession
from portal.services.integrations.base import requested_days
from portal.services.integrations.research import fetch_overview

router = APIRouter()


@router.get("/api/v1/research/overview", response_model=ApiResponse[ResearchOverviewResponse])
@router.get("/api/v1/dashboard/research", response_model=ApiResponse[ResearchOverviewResponse])
async def research_overview(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[ResearchOverviewQuery, Query()],
) -> ApiResponse[ResearchOverviewResponse]:
    model_out, meta = await fetch_overview(
        session=db,
        user=auth.user,
        scope=query.scope.strip(),
        days=requested_days(query.days),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)
