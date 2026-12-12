"""AIStation 算力服务与驾驶舱路由。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from portal.core.responses import ok_envelope
from portal.schemas.aistation import (
    ComputeApplicationResponse,
    ComputeFaqClickResponse,
    ComputeHealthResponse,
    ComputeImageListResponse,
    ComputeImagesQuery,
    ComputeJobDetailQuery,
    ComputeJobDetailResponse,
    ComputeJobSectionResponse,
    ComputeListQuery,
    ComputeListResponse,
    ComputeOverviewResponse,
    ComputeRankingsQuery,
    ComputeRankingsResponse,
    ComputeResourcesQuery,
    ComputeResourcesResponse,
    PersonalComputeQuery,
    PersonalComputeResponse,
)
from portal.schemas.common import ApiResponse
from portal.services.auth.session import (
    AppSettings,
    CacheRedis,
    CurrentAdmin,
    CurrentUser,
    CurrentWriteUser,
    DBSession,
)
from portal.services.integrations.aistation import (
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
from portal.services.integrations.aistation_application import (
    get_application_guidance,
    record_faq_click,
)
from portal.services.integrations.aistation_sm2 import AIStationError
from portal.services.integrations.base import requested_days

router = APIRouter()


@router.get("/api/v1/dashboard/resources", response_model=ApiResponse[ComputeResourcesResponse])
async def dashboard_resources(
    request: Request,
    response: Response,
    _auth: CurrentAdmin,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[ComputeResourcesQuery, Query()],
) -> ApiResponse[ComputeResourcesResponse]:
    days = requested_days(query.days)
    model_out, meta = await fetch_dashboard_resources(
        session=db,
        settings=settings,
        redis_helper=redis_helper,
        gpu_model=query.gpu_model,
        days=days,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/v1/dashboard/rankings", response_model=ApiResponse[ComputeRankingsResponse])
async def dashboard_rankings(
    request: Request,
    response: Response,
    _auth: CurrentAdmin,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[ComputeRankingsQuery, Query()],
) -> ApiResponse[ComputeRankingsResponse]:
    days = requested_days(query.days)
    model_out, meta = await fetch_dashboard_rankings(
        session=db,
        settings=settings,
        redis_helper=redis_helper,
        scope=query.scope,
        days=days,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/v1/compute/overview", response_model=ApiResponse[ComputeOverviewResponse])
@router.get("/api/aistation/overview", response_model=ApiResponse[ComputeOverviewResponse])
async def compute_overview(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> ApiResponse[ComputeOverviewResponse]:
    model_out, meta = await fetch_compute_overview(
        session=db,
        user=auth.user,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/v1/compute/application", response_model=ApiResponse[ComputeApplicationResponse])
async def compute_application_guidance(
    response: Response,
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
) -> ApiResponse[ComputeApplicationResponse]:
    data = await get_application_guidance(db, settings=settings)
    return ok_envelope(response, data)


@router.post(
    "/api/v1/compute/application/faqs/{question_id}/click",
    response_model=ApiResponse[ComputeFaqClickResponse],
)
async def compute_application_faq_click(
    question_id: str,
    response: Response,
    _auth: CurrentWriteUser,
    db: DBSession,
) -> ApiResponse[ComputeFaqClickResponse]:
    data = await record_faq_click(db, question_id=question_id)
    return ok_envelope(response, data)


@router.get("/api/v1/compute/jobs", response_model=ApiResponse[ComputeListResponse])
@router.get("/api/v1/compute/services", response_model=ApiResponse[ComputeListResponse])
async def compute_lists(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[ComputeListQuery, Query()],
) -> ApiResponse[ComputeListResponse]:
    kind = "compute_jobs" if request.url.path.endswith("/jobs") else "compute_services"
    model_out, meta = await fetch_compute_jobs_or_services(
        session=db,
        user=auth.user,
        settings=settings,
        redis_helper=redis_helper,
        query=query,
        list_kind=kind,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/v1/compute/images", response_model=ApiResponse[ComputeImageListResponse])
async def compute_images(
    request: Request,
    response: Response,
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[ComputeImagesQuery, Query()],
) -> ApiResponse[ComputeImageListResponse]:
    model_out, meta = await fetch_compute_images(
        session=db,
        settings=settings,
        redis_helper=redis_helper,
        q=query.q,
        page=query.page,
        page_size=query.page_size,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/v1/compute/jobs/{job_id}", response_model=ApiResponse[ComputeJobDetailResponse])
async def compute_job_detail(
    job_id: str,
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[ComputeJobDetailQuery, Query()],
) -> ApiResponse[ComputeJobDetailResponse]:
    model_out, meta = await fetch_compute_job_detail(
        session=db,
        user=auth.user,
        job_id=job_id,
        kind=query.kind,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get(
    "/api/v1/compute/jobs/{job_id}/pods",
    response_model=ApiResponse[ComputeJobSectionResponse],
)
@router.get(
    "/api/v1/compute/jobs/{job_id}/performance",
    response_model=ApiResponse[ComputeJobSectionResponse],
)
@router.get(
    "/api/v1/compute/jobs/{job_id}/logs",
    response_model=ApiResponse[ComputeJobSectionResponse],
)
async def compute_job_section(
    job_id: str,
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[ComputeJobDetailQuery, Query()],
) -> ApiResponse[ComputeJobSectionResponse]:
    section = request.url.path.rsplit("/", 1)[1]
    model_out, meta = await fetch_compute_job_section(
        session=db,
        user=auth.user,
        job_id=job_id,
        section=section,
        kind=query.kind,
        settings=settings,
        redis_helper=redis_helper,
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/v1/personal/aistation", response_model=ApiResponse[PersonalComputeResponse])
async def personal_aistation(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[PersonalComputeQuery, Query()],
) -> ApiResponse[PersonalComputeResponse]:
    model_out, meta = await fetch_personal_aistation(
        session=db,
        user=auth.user,
        query=query,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/aistation/health", response_model=ApiResponse[ComputeHealthResponse])
async def aistation_health(
    response: Response,
    _auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> ApiResponse[ComputeHealthResponse]:
    client = await make_aistation_client(db, settings=settings, redis_helper=redis_helper)
    try:
        await client.get_token()
        return ok_envelope(response, ComputeHealthResponse(ok=True))
    except AIStationError as exc:
        return ok_envelope(response, ComputeHealthResponse(ok=False, error=str(exc)))
