"""全站 HTTP 路由聚合导出。"""

from portal.routers.about import router as about_router
from portal.routers.aistation import router as aistation_router
from portal.routers.auth import router as auth_router
from portal.routers.config import router as config_router
from portal.routers.datahub import router as datahub_router
from portal.routers.dify import router as dify_router
from portal.routers.documents import router as documents_router
from portal.routers.newapi import router as newapi_router
from portal.routers.news import router as news_router
from portal.routers.personal import router as personal_router
from portal.routers.research import router as research_router
from portal.routers.users import router as users_router
from portal.routers.web import router as web_router

ALL_ROUTERS = (
    auth_router,
    config_router,
    users_router,
    news_router,
    about_router,
    documents_router,
    personal_router,
    newapi_router,
    aistation_router,
    dify_router,
    research_router,
    datahub_router,
    web_router,
)

__all__ = [
    "ALL_ROUTERS",
    "about_router",
    "aistation_router",
    "auth_router",
    "config_router",
    "datahub_router",
    "dify_router",
    "documents_router",
    "newapi_router",
    "news_router",
    "personal_router",
    "research_router",
    "users_router",
    "web_router",
]
