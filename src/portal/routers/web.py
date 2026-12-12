"""页面宿主、Vite 静态资源安全交付、健康探针与 frontend-bootstrap 路由。"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from portal.core.limiter import extract_client_ip, limiter
from portal.core.logging import write_es_documents
from portal.core.responses import ok_envelope
from portal.schemas.common import ApiResponse
from portal.schemas.web import (
    ClientLogAckResponse,
    ClientLogItem,
    FrontendBootstrapResponse,
    HealthResponse,
    VersionResponse,
)
from portal.services.auth.session import (
    AppSettings,
    CacheRedis,
    CurrentUser,
    DBSession,
    OptionalAuth,
)
from portal.services.news import get_public_article, is_archived_article
from portal.services.web import build_bootstrap_payload, inject_boot_into_html

router = APIRouter(tags=["web"])

_CLIENT_LOG_MAX_BODY = 64 * 1024
_CLIENT_LOG_MAX_BATCH = 50
_CLIENT_LOG_ALLOWED_FIELDS = frozenset(
    {
        "type",
        "level",
        "message",
        "stack",
        "url",
        "method",
        "status",
        "duration_ms",
        "name",
        "ua",
        "path",
        "referrer",
        "metric",
        "value",
        "rating",
    }
)
_CLIENT_LOG_LIMITS: dict[str, int] = {
    "message": 512,
    "stack": 2000,
    "url": 512,
    "path": 256,
    "name": 128,
    "ua": 200,
    "referrer": 512,
    "metric": 64,
    "type": 32,
    "level": 16,
    "method": 16,
}


def _clean_client_log_item(item: ClientLogItem) -> dict[str, Any]:
    raw_dict = item.model_dump(exclude_none=True)
    doc: dict[str, Any] = {
        "@timestamp": item.ts or time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    }
    for key, value in raw_dict.items():
        if key not in _CLIENT_LOG_ALLOWED_FIELDS or isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            doc[key] = value
        elif isinstance(value, str):
            doc[key] = value[: _CLIENT_LOG_LIMITS.get(key, 256)]
    return doc


def _load_dist_html(settings: AppSettings, filename: str) -> str:
    target = settings.frontend_dist_dir / filename
    if not target.is_file():
        raise HTTPException(503, "门户前端尚未构建。")
    return target.read_text(encoding="utf-8")


@router.get("/")
async def landing(
    auth: OptionalAuth,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> HTMLResponse:
    raw_html = _load_dist_html(settings, "v2.html")
    boot = None
    if auth is not None:
        boot = await build_bootstrap_payload(
            auth=auth,
            session=db,
            settings=settings,
            redis_helper=redis_helper,
        )
    rendered = inject_boot_into_html(raw_html, boot, is_console=True)
    return HTMLResponse(rendered)


@router.get("/index.html")
async def index_redirect() -> RedirectResponse:
    return RedirectResponse("/", status_code=302)


@router.get("/v2.html")
async def console_page(
    auth: OptionalAuth,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    if auth is None:
        return RedirectResponse("/login", status_code=302)
    raw_html = _load_dist_html(settings, "v2.html")
    boot = await build_bootstrap_payload(
        auth=auth,
        session=db,
        settings=settings,
        redis_helper=redis_helper,
    )
    return HTMLResponse(inject_boot_into_html(raw_html, boot, is_console=True))


@router.get("/news")
@router.get("/news.html")
@router.get("/news/{news_id}")
async def news_shell_page(
    auth: OptionalAuth,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    news_id: str = "",
) -> HTMLResponse:
    status_code = 200
    if news_id:
        if not re.fullmatch(r"[0-9]+", news_id):
            status_code = 404
        elif (
            await get_public_article(db, int(news_id)) is None
            and not await is_archived_article(db, int(news_id))
        ):
            status_code = 404
    raw_html = _load_dist_html(settings, "v2.html")
    boot = None
    if auth is not None:
        boot = await build_bootstrap_payload(
            auth=auth,
            session=db,
            settings=settings,
            redis_helper=redis_helper,
        )
    return HTMLResponse(
        inject_boot_into_html(raw_html, boot, is_console=True),
        status_code=status_code,
    )


@router.get("/about")
@router.get("/about.html")
async def about_shell_page(
    auth: OptionalAuth,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> HTMLResponse:
    return await landing(auth=auth, db=db, settings=settings, redis_helper=redis_helper)


@router.get("/frontend-assets/{filename:path}")
async def frontend_asset(filename: str, settings: AppSettings) -> FileResponse:
    if any(part.startswith(".") for part in Path(filename).parts):
        raise HTTPException(404, "资源不存在。")
    dist_root = settings.frontend_dist_dir.resolve()
    target = (dist_root / filename).resolve()
    if not target.is_relative_to(dist_root) or not target.is_file():
        raise HTTPException(404, "资源不存在。")
    return FileResponse(target)


@router.get(
    "/api/v1/frontend-bootstrap",
    response_model=ApiResponse[FrontendBootstrapResponse],
)
async def frontend_bootstrap(
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> ApiResponse[FrontendBootstrapResponse]:
    boot = await build_bootstrap_payload(
        auth=auth,
        session=db,
        settings=settings,
        redis_helper=redis_helper,
    )
    return ok_envelope(response, boot)


@router.get("/version", response_model=VersionResponse)
async def version_info(response: Response, settings: AppSettings) -> VersionResponse:
    response.headers["Cache-Control"] = "no-store"
    return VersionResponse(
        version=settings.app_version,
        commit=settings.git_commit,
        build_time=settings.build_time,
        release_time=settings.release_time,
    )


@router.post("/api/v1/client-logs", response_model=ClientLogAckResponse)
@limiter.limit("120/minute")
async def ingest_client_logs(
    request: Request,
    settings: AppSettings,
) -> ClientLogAckResponse | JSONResponse:
    """公开端点接收浏览器端错误与性能日志，按白名单清洗后异步上报 ES。"""
    raw = await request.body()
    if len(raw) > _CLIENT_LOG_MAX_BODY:
        return JSONResponse({"ok": False}, status_code=413)
    try:
        payload = json.loads(raw or b"[]")
    except (ValueError, UnicodeError):
        return JSONResponse({"ok": False}, status_code=400)
    items = payload if isinstance(payload, list) else [payload]
    ip = extract_client_ip(request)
    docs: list[dict[str, Any]] = []
    for raw_item in items[:_CLIENT_LOG_MAX_BATCH]:
        if isinstance(raw_item, dict):
            try:
                parsed_item = ClientLogItem.model_validate(raw_item)
            except ValidationError:
                continue
            doc = _clean_client_log_item(parsed_item)
            doc["ip"] = ip
            docs.append(doc)
    if docs:
        await write_es_documents(
            docs,
            settings=settings,
            prefix=settings.es_frontend_index_prefix or "portal-frontend",
        )
    return ClientLogAckResponse(ok=True)


@router.get("/healthz", response_model=HealthResponse)
@router.get("/auth/healthz", response_model=HealthResponse)
@router.get("/api/healthz", response_model=HealthResponse)
async def healthz(
    response: Response,
    db: DBSession,
    redis_helper: CacheRedis,
    settings: AppSettings,
) -> HealthResponse:
    try:
        await db.execute(text("SELECT 1"))
        await redis_helper.client.ping()
    except (SQLAlchemyError, RedisError) as exc:
        raise HTTPException(503, f"依赖服务不可用：{exc}") from exc
    response.headers["Cache-Control"] = "no-store"
    return HealthResponse(
        ok=True,
        service="portal",
        authentication=settings.auth_mode,
    )
