"""科研助手 HTTP 路由。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response

from portal.auth.session import AppSettings, CacheRedis, CurrentUser, DBSession
from portal.core.responses import ok_response
from portal.integrations.research.service import fetch_overview

router = APIRouter()


def _requested_days(days: int) -> int:
    if days not in (7, 30):
        raise HTTPException(400, "日期范围只支持 7 天或 30 天。")
    return days


@router.get("/api/v1/research/overview")
@router.get("/api/v1/dashboard/research")
async def research_overview(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    days: int = 30,
    scope: str = "",
) -> Response:
    res = await fetch_overview(
        session=db,
        user=auth.user,
        scope=scope.strip(),
        days=_requested_days(days),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(res, meta=res.get("_meta"))
