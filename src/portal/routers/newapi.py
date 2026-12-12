"""模型服务（NewAPI）HTTP 路由。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, Response

from portal.core.responses import current_request_id, ok_envelope
from portal.schemas.common import ApiResponse
from portal.schemas.newapi import (
    ModelCatalogQuery,
    ModelCatalogResponse,
    ModelCredentialBind,
    ModelCredentialResponse,
    ModelDashboardQuery,
    ModelDashboardResponse,
    ModelKeyCreate,
    ModelKeyCreateResponse,
    ModelKeyListResponse,
    ModelKeyRevealResponse,
    ModelKeysQuery,
    ModelLogListResponse,
    ModelLogsQuery,
    ModelOverviewQuery,
    ModelOverviewResponse,
)
from portal.services.auth.session import (
    AppSettings,
    CacheRedis,
    CurrentUser,
    CurrentWriteUser,
    DBSession,
)
from portal.services.integrations.base import requested_days
from portal.services.integrations.newapi import (
    clear_personal_credential,
    create_model_key,
    export_model_logs_csv,
    fetch_model_catalog,
    fetch_model_dashboard,
    fetch_model_logs,
    fetch_model_overview,
    get_credential_status,
    list_model_keys,
    reveal_model_key,
    save_personal_credential,
)

router = APIRouter()


@router.get("/api/v1/model/credential", response_model=ApiResponse[ModelCredentialResponse])
async def model_credential_get(
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> ApiResponse[ModelCredentialResponse]:
    data = await get_credential_status(
        db, user=auth.user, settings=settings, redis_helper=redis_helper
    )
    return ok_envelope(response, data)


@router.post("/api/v1/model/credential", response_model=ApiResponse[ModelCredentialResponse])
async def model_credential_save(
    response: Response,
    auth: CurrentWriteUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    payload: ModelCredentialBind,
) -> ApiResponse[ModelCredentialResponse]:
    res = await save_personal_credential(
        db,
        user=auth.user,
        token=payload.token,
        settings=settings,
        redis_helper=redis_helper,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_envelope(response, res)


@router.delete("/api/v1/model/credential", response_model=ApiResponse[ModelCredentialResponse])
async def model_credential_delete(
    response: Response,
    auth: CurrentWriteUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> ApiResponse[ModelCredentialResponse]:
    res = await clear_personal_credential(
        db,
        user=auth.user,
        settings=settings,
        redis_helper=redis_helper,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_envelope(response, res)


@router.get("/api/v1/model/overview", response_model=ApiResponse[ModelOverviewResponse])
@router.get("/api/v1/model/usage", response_model=ApiResponse[ModelOverviewResponse])
async def model_overview(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[ModelOverviewQuery, Query()],
) -> ApiResponse[ModelOverviewResponse]:
    requested_days(query.days)
    model_out, meta = await fetch_model_overview(
        session=db,
        user=auth.user,
        query=query,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/v1/model/catalog", response_model=ApiResponse[ModelCatalogResponse])
async def model_catalog(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[ModelCatalogQuery, Query()],
) -> ApiResponse[ModelCatalogResponse]:
    model_out, meta = await fetch_model_catalog(
        session=db,
        user=auth.user,
        query=query,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/v1/model/logs", response_model=ApiResponse[ModelLogListResponse])
async def model_logs(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[ModelLogsQuery, Query()],
) -> ApiResponse[ModelLogListResponse]:
    model_out, meta = await fetch_model_logs(
        session=db,
        user=auth.user,
        query=query,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/v1/model/logs/export")
async def model_logs_export(
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[ModelLogsQuery, Query()],
) -> Response:
    csv_bytes = await export_model_logs_csv(
        session=db,
        user=auth.user,
        query=query,
        settings=settings,
        redis_helper=redis_helper,
    )
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="model-logs.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/v1/model/keys", response_model=ApiResponse[ModelKeyListResponse])
async def model_keys(
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[ModelKeysQuery, Query()],
) -> ApiResponse[ModelKeyListResponse]:
    model_out, meta = await list_model_keys(
        session=db,
        user=auth.user,
        page=query.page,
        page_size=query.page_size,
        settings=settings,
        redis_helper=redis_helper,
    )
    return ok_envelope(response, model_out, meta=meta)


@router.post("/api/v1/model/keys", response_model=ApiResponse[ModelKeyCreateResponse])
async def model_key_create(
    response: Response,
    auth: CurrentWriteUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    payload: ModelKeyCreate,
) -> ApiResponse[ModelKeyCreateResponse]:
    model_out, meta = await create_model_key(
        session=db,
        user=auth.user,
        name=payload.name,
        settings=settings,
        redis_helper=redis_helper,
    )
    return ok_envelope(response, model_out, meta=meta)


@router.post(
    "/api/v1/model/keys/{key_id}/reveal",
    response_model=ApiResponse[ModelKeyRevealResponse],
)
async def model_key_reveal(
    key_id: str,
    response: Response,
    auth: CurrentWriteUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> ApiResponse[ModelKeyRevealResponse]:
    model_out, meta = await reveal_model_key(
        session=db,
        user=auth.user,
        key_id=key_id,
        settings=settings,
        redis_helper=redis_helper,
    )
    return ok_envelope(response, model_out, meta=meta)


@router.get("/api/v1/dashboard/model", response_model=ApiResponse[ModelDashboardResponse])
async def model_dashboard(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[ModelDashboardQuery, Query()],
) -> ApiResponse[ModelDashboardResponse]:
    if query.overview == "platform" and auth.user.role_code not in ("admin", "super_admin"):
        raise HTTPException(403, "仅管理员可以执行此操作。")
    requested_days(query.days)
    model_out, meta = await fetch_model_dashboard(
        session=db,
        user=auth.user,
        query=query,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, model_out, meta=meta)
