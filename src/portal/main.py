"""FastAPI 应用装配、生命周期与中间件链路。"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from asgi_correlation_id import CorrelationIdMiddleware
from fastapi import FastAPI, Request, Response

from portal import __version__
from portal.auth.router import router as auth_router
from portal.core.config import Settings, get_settings
from portal.core.db import dispose_db_engine, init_db_engine
from portal.core.limiter import configure_limiter, limiter
from portal.core.logging import configure_logging
from portal.core.redis import close_redis, init_redis
from portal.core.responses import register_exception_handlers


@asynccontextmanager
async def _default_lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    configure_logging(settings.log_level)
    init_db_engine(settings)
    init_redis(settings)
    try:
        yield
    finally:
        await close_redis()
        await dispose_db_engine()


def create_app(
    settings: Settings | None = None,
    *,
    manage_lifespan: bool = True,
) -> FastAPI:
    """构建 AI4S 统一门户新后端 FastAPI 应用实例。"""
    cfg = settings or get_settings()
    app = FastAPI(
        title="AI4S Portal Backend",
        version=__version__,
        docs_url=None if cfg.is_prod else "/docs",
        redoc_url=None if cfg.is_prod else "/redoc",
        openapi_url=None if cfg.is_prod else "/openapi.json",
        lifespan=_default_lifespan if manage_lifespan else None,
    )
    app.state.settings = cfg
    configure_limiter(cfg)
    app.state.limiter = limiter

    register_exception_handlers(app)

    @app.middleware("http")
    async def request_scope_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        refresh = request.query_params.get("refresh") in ("1", "true", "yes")
        request.state.bypass_cache = refresh
        return await call_next(request)

    app.add_middleware(CorrelationIdMiddleware)

    app.include_router(auth_router)
    return app
