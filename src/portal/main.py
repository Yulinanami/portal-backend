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
from portal.integrations.aistation.router import router as aistation_router
from portal.integrations.base import close_http_client, init_http_client
from portal.integrations.datahub.router import router as data_router
from portal.integrations.dify.router import router as dify_router
from portal.integrations.dify.service import fetch_agent_snapshot
from portal.integrations.newapi.router import router as newapi_router
from portal.integrations.newapi.service import fetch_model_overview
from portal.integrations.research.router import router as research_router
from portal.modules.about.router import router as about_router
from portal.modules.config.router import router as config_router
from portal.modules.documents.router import router as documents_router
from portal.modules.news.router import router as news_router
from portal.modules.personal.router import router as personal_router
from portal.modules.personal.service import register_personal_overview_hooks
from portal.modules.users.router import router as users_router
from portal.modules.web.router import router as web_router


@asynccontextmanager
async def _default_lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    configure_logging(settings.log_level)
    init_db_engine(settings)
    init_redis(settings)
    init_http_client()
    try:
        yield
    finally:
        await close_http_client()
        await close_redis()
        await dispose_db_engine()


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
        return await call_next(request)

    app.add_middleware(CorrelationIdMiddleware)

    register_personal_overview_hooks(
        model_overview=fetch_model_overview,
        agent_snapshot=fetch_agent_snapshot,
    )

    app.include_router(auth_router)
    app.include_router(config_router)
    app.include_router(users_router)
    app.include_router(news_router)
    app.include_router(about_router)
    app.include_router(documents_router)
    app.include_router(personal_router)
    app.include_router(newapi_router)
    app.include_router(aistation_router)
    app.include_router(dify_router)
    app.include_router(research_router)
    app.include_router(data_router)
    app.include_router(web_router)
    return app
