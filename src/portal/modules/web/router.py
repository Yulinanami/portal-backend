"""页面宿主、Vite 静态资源安全交付、健康探针与 frontend-bootstrap 路由。"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from portal.auth.session import (
    AppSettings,
    CacheRedis,
    CurrentUser,
    DBSession,
    OptionalAuth,
)
from portal.core.responses import ok_response
from portal.modules.news.service import get_public_article
from portal.modules.web.service import build_bootstrap_payload, inject_boot_into_html

router = APIRouter()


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
        elif await get_public_article(db, int(news_id)) is None:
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


@router.get("/api/v1/frontend-bootstrap")
async def frontend_bootstrap(
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
) -> Response:
    boot = await build_bootstrap_payload(
        auth=auth,
        session=db,
        settings=settings,
        redis_helper=redis_helper,
    )
    return ok_response(boot)


@router.get("/healthz")
@router.get("/auth/healthz")
@router.get("/api/healthz")
async def healthz(
    db: DBSession,
    redis_helper: CacheRedis,
    settings: AppSettings,
) -> JSONResponse:
    try:
        await db.execute(text("SELECT 1"))
        await redis_helper.client.ping()
    except (SQLAlchemyError, RedisError) as exc:
        raise HTTPException(503, f"依赖服务不可用：{exc}") from exc
    return JSONResponse(
        {
            "ok": True,
            "service": "portal",
            "authentication": settings.auth_mode,
        },
        headers={"Cache-Control": "no-store"},
    )
