"""AIStation 算力服务与驾驶舱路由。"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from portal.auth.session import (
    AppSettings,
    CacheRedis,
    CurrentAdmin,
    CurrentUser,
    CurrentWriteUser,
    DBSession,
)
from portal.core.responses import ok_response
from portal.integrations.aistation.application import (
    get_application_guidance,
    record_faq_click,
)
from portal.integrations.aistation.service import (
    fetch_compute_images,
    fetch_compute_job_detail,
    fetch_compute_job_section,
    fetch_compute_jobs_or_services,
    fetch_compute_overview,
    fetch_dashboard_rankings,
    fetch_dashboard_resources,
    fetch_personal_aistation,
    make_aistation_client,
)
from portal.integrations.aistation.sm2 import AIStationError
from portal.integrations.base import requested_days

router = APIRouter()


@router.get("/api/v1/dashboard/resources")
async def dashboard_resources(
    request: Request,
    _auth: CurrentAdmin,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    days: int = 7,
) -> Response:
    res = await fetch_dashboard_resources(
        session=db,
        settings=settings,
        redis_helper=redis_helper,
        params=dict(request.query_params),
        days=requested_days(days),
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/dashboard/rankings")
async def dashboard_rankings(
    request: Request,
    _auth: CurrentAdmin,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    days: int = 7,
) -> Response:
    res = await fetch_dashboard_rankings(
        session=db,
        settings=settings,
        redis_helper=redis_helper,
        params=dict(request.query_params),
        days=requested_days(days),
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/compute/overview")
@router.get("/api/aistation/overview")
async def compute_overview(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    res = await fetch_compute_overview(
        session=db,
        user=auth.user,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/compute/application")
async def compute_application_guidance(
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
) -> Response:
    data = await get_application_guidance(db, settings=settings)
    return ok_response(data)


@router.post("/api/v1/compute/application/faqs/{question_id}/click")
async def compute_application_faq_click(
    question_id: str,
    _auth: CurrentWriteUser,
    db: DBSession,
) -> Response:
    data = await record_faq_click(db, question_id=question_id)
    return ok_response(data)


@router.get("/api/v1/compute/jobs")
@router.get("/api/v1/compute/services")
async def compute_lists(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    kind = "compute_jobs" if request.url.path.endswith("/jobs") else "compute_services"
    res = await fetch_compute_jobs_or_services(
        session=db,
        user=auth.user,
        settings=settings,
        redis_helper=redis_helper,
        params=dict(request.query_params),
        list_kind=kind,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/compute/images")
async def compute_images(
    request: Request,
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    res = await fetch_compute_images(
        session=db,
        settings=settings,
        redis_helper=redis_helper,
        params=dict(request.query_params),
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/compute/jobs/{job_id}")
async def compute_job_detail(
    job_id: str,
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    res = await fetch_compute_job_detail(
        session=db,
        user=auth.user,
        job_id=job_id,
        params=dict(request.query_params),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/compute/jobs/{job_id}/pods")
@router.get("/api/v1/compute/jobs/{job_id}/performance")
@router.get("/api/v1/compute/jobs/{job_id}/logs")
async def compute_job_section(
    job_id: str,
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    section = request.url.path.rsplit("/", 1)[1]
    res = await fetch_compute_job_section(
        session=db,
        user=auth.user,
        job_id=job_id,
        section=section,
        params=dict(request.query_params),
        settings=settings,
        redis_helper=redis_helper,
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/personal/aistation")
async def personal_aistation(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    days: int = 30,
) -> Response:
    params = dict(request.query_params)
    has_range = bool(str(params.get("from") or "").strip() or str(params.get("to") or "").strip())
    resolved_days = days if has_range else requested_days(days)
    res = await fetch_personal_aistation(
        session=db,
        user=auth.user,
        params=params,
        days=resolved_days,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/aistation/health")
async def aistation_health(
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    client = await make_aistation_client(db, settings=settings, redis_helper=redis_helper)
    try:
        await client.get_token()
        return ok_response({"ok": True})
    except AIStationError as exc:
        return ok_response({"ok": False, "error": str(exc)})
