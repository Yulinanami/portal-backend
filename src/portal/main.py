"""FastAPI 应用装配、生命周期与中间件链路。"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import structlog
from asgi_correlation_id import CorrelationIdMiddleware
from fastapi import FastAPI, Request, Response
from fastapi.responses import ORJSONResponse

from portal import __version__
from portal.core.config import Settings, get_settings
from portal.core.limiter import configure_limiter, extract_client_ip, limiter
from portal.core.logging import configure_logging, shutdown_es_logging
from portal.core.redis import close_redis, init_redis
from portal.core.responses import register_exception_handlers
from portal.database import dispose_db_engine, init_db_engine
from portal.routers import ALL_ROUTERS
from portal.services.integrations.base import close_http_client, init_http_client

_QUIET_LOG_PATHS = frozenset({"/healthz", "/api/healthz", "/auth/healthz"})
_QUIET_LOG_PREFIXES = ("/frontend-assets/", "/sso-assets/")

_app_logger = structlog.get_logger("portal.app")
_http_logger = structlog.get_logger("portal.http")


def _is_quiet_path(path: str) -> bool:
    return path in _QUIET_LOG_PATHS or path.startswith(_QUIET_LOG_PREFIXES)


@asynccontextmanager
async def _default_lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    configure_logging(settings.log_level, app_env=settings.app_env, settings=settings)
    init_db_engine(settings)
    init_redis(settings)
    init_http_client()
    _app_logger.info("portal_started", version=__version__, app_env=settings.app_env)
    try:
        yield
    finally:
        await close_http_client()
        await close_redis()
        await dispose_db_engine()
        _app_logger.info("portal_stopped")
        shutdown_es_logging()


def create_app(
    settings: Settings | None = None,
    *,
    manage_lifespan: bool = True,
) -> FastAPI:
    """构建 AI4S 统一门户新后端 FastAPI 应用实例。"""
    cfg = settings or get_settings()
    docs_on = not cfg.is_prod or cfg.docs_enabled
    app = FastAPI(
        title="AI4S Portal Backend",
        version=__version__,
        default_response_class=ORJSONResponse,
        docs_url="/docs" if docs_on else None,
        redoc_url="/redoc" if docs_on else None,
        openapi_url="/openapi.json" if docs_on else None,
        lifespan=_default_lifespan if manage_lifespan else None,
    )
    app.state.settings = cfg
    if settings is not None:
        app.dependency_overrides[get_settings] = lambda: cfg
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
        path = request.url.path
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            method=request.method,
            path=path,
            client_ip=extract_client_ip(request),
        )
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 1)
            if status_code >= 500:
                _http_logger.error(
                    "http_request", status_code=status_code, duration_ms=duration_ms
                )
            elif status_code >= 400 and status_code != 401:
                _http_logger.warning(
                    "http_request", status_code=status_code, duration_ms=duration_ms
                )
            elif _is_quiet_path(path):
                _http_logger.debug(
                    "http_request", status_code=status_code, duration_ms=duration_ms
                )
            else:
                _http_logger.info(
                    "http_request", status_code=status_code, duration_ms=duration_ms
                )
            structlog.contextvars.clear_contextvars()

    app.add_middleware(CorrelationIdMiddleware)

    for router in ALL_ROUTERS:
        app.include_router(router)
    return app
