"""模型服务（NewAPI）HTTP 路由。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response

from portal.auth.session import (
    AppSettings,
    CacheRedis,
    CurrentUser,
    CurrentWriteUser,
    DBSession,
)
from portal.core.responses import current_request_id, ok_response
from portal.integrations.newapi.schemas import CredentialIn, ModelKeyIn
from portal.integrations.newapi.service import (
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


def _requested_days(days: int = 30) -> int:
    if days not in (7, 30):
        raise HTTPException(400, "日期范围只支持 7 天或 30 天。")
    return days


@router.get("/api/v1/model/credential")
async def model_credential_get(
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    return ok_response(
        await get_credential_status(
            db, user=auth.user, settings=settings, redis_helper=redis_helper
        )
    )


@router.post("/api/v1/model/credential")
async def model_credential_save(
    auth: CurrentWriteUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    payload: CredentialIn,
) -> Response:
    res = await save_personal_credential(
        db,
        user=auth.user,
        token=payload.token,
        settings=settings,
        redis_helper=redis_helper,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_response(res)


@router.delete("/api/v1/model/credential")
async def model_credential_delete(
    auth: CurrentWriteUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    res = await clear_personal_credential(
        db,
        user=auth.user,
        settings=settings,
        redis_helper=redis_helper,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_response(res)


@router.get("/api/v1/model/overview")
@router.get("/api/v1/model/usage")
async def model_overview(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    days: int = 30,
) -> Response:
    bypass = bool(getattr(request.state, "bypass_cache", False))
    res = await fetch_model_overview(
        session=db,
        user=auth.user,
        days=_requested_days(days),
        params=dict(request.query_params),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass,
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/model/catalog")
async def model_catalog(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    bypass = bool(getattr(request.state, "bypass_cache", False))
    res = await fetch_model_catalog(
        session=db,
        user=auth.user,
        params=dict(request.query_params),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass,
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/model/logs")
async def model_logs(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    bypass = bool(getattr(request.state, "bypass_cache", False))
    res = await fetch_model_logs(
        session=db,
        user=auth.user,
        params=dict(request.query_params),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass,
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/model/logs/export")
async def model_logs_export(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    csv_bytes = await export_model_logs_csv(
        session=db,
        user=auth.user,
        params=dict(request.query_params),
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


@router.get("/api/v1/model/keys")
async def model_keys(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    res = await list_model_keys(
        session=db,
        user=auth.user,
        params=dict(request.query_params),
        settings=settings,
        redis_helper=redis_helper,
    )
    return ok_response(res, meta=res.get("_meta"))


@router.post("/api/v1/model/keys")
async def model_key_create(
    auth: CurrentWriteUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    payload: ModelKeyIn,
) -> Response:
    res = await create_model_key(
        session=db,
        user=auth.user,
        data=payload.model_dump(),
        settings=settings,
        redis_helper=redis_helper,
    )
    return ok_response(res, meta=res.get("_meta"))


@router.post("/api/v1/model/keys/{key_id}/reveal")
async def model_key_reveal(
    key_id: str,
    auth: CurrentWriteUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    res = await reveal_model_key(
        session=db,
        user=auth.user,
        key_id=key_id,
        settings=settings,
        redis_helper=redis_helper,
    )
    return ok_response(res, meta=res.get("_meta"))


@router.get("/api/v1/dashboard/model")
async def model_dashboard(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    days: int = 30,
) -> Response:
    if request.query_params.get("overview") == "platform" and auth.user.role_code not in (
        "admin",
        "super_admin",
    ):
        raise HTTPException(403, "仅管理员可以执行此操作。")
    bypass = bool(getattr(request.state, "bypass_cache", False))
    res = await fetch_model_dashboard(
        session=db,
        user=auth.user,
        days=_requested_days(days),
        params=dict(request.query_params),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass,
    )
    return ok_response(res, meta=res.get("_meta"))
