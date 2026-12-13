"""全站 Schema 契约、`response_model` 强制覆盖、OpenAPI 结构与响应校验异常测试。"""

from __future__ import annotations

import inspect
from typing import Any

import httpx
from fastapi import APIRouter
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.config import Settings
from portal.core.redis import RedisHelper
from portal.routers import ALL_ROUTERS
from tests.conftest import issue_auth_headers, make_user

# 明确声明非 JSON 响应（HTML 视图、302 跳转、静态资源、图片二进制、CSV 导出）的路由路径
_NON_JSON_PATHS = frozenset(
    {
        "/",
        "/index.html",
        "/v2.html",
        "/news",
        "/news.html",
        "/news/{news_id}",
        "/about",
        "/about.html",
        "/frontend-assets/{filename:path}",
        "/login",
        "/login.html",
        "/start",
        "/go",
        "/admin-login",
        "/sso/begin",
        "/sso/callback",
        "/auth/callback",
        "/logout",
        "/sso-assets/{name}",
        "/sso/launch",
        "/sso/research",
        "/apps/research",
        "/sso/datahub",
        "/sso/skillhub",
        "/sso/mcphub",
        "/sso/edu",
        "/sso/newapi",
        "/sso/aistation",
        "/sso/dify",
        "/apps/agentlab",
        "/apps/newapi",
        "/apps/aist",
        "/apps/aistation",
        "/apps/dify",
        "/api/v1/news/assets/{asset_id}",
        "/api/v1/model/logs/export",
    }
)


def test_every_json_route_declares_response_model_and_typed_queries() -> None:
    missing_response_model: list[str] = []
    dynamic_query_routes: list[str] = []

    for router in ALL_ROUTERS:
        assert isinstance(router, APIRouter)
        assert router.tags, f"路由模块未声明 tags: {router}"
        for route in router.routes:
            if not isinstance(route, APIRoute):
                continue
            source = inspect.getsource(route.endpoint)
            if "request.query_params" in source:
                dynamic_query_routes.append(f"{sorted(route.methods)} {route.path}")
            if route.path in _NON_JSON_PATHS:
                continue
            if route.response_model is None:
                missing_response_model.append(f"{sorted(route.methods)} {route.path}")

    assert not missing_response_model, f"缺少 response_model 的 JSON 路由: {missing_response_model}"
    assert not dynamic_query_routes, f"禁止使用动态 query_params 的路由: {dynamic_query_routes}"


async def test_openapi_exposes_domain_request_and_response_schemas(
    client: httpx.AsyncClient,
) -> None:
    resp = await client.get("/openapi.json")
    assert resp.status_code == 200
    spec = resp.json()
    schemas = set((spec.get("components") or {}).get("schemas") or {})

    expected_models = {
        "WhoamiResponse",
        "SessionResponse",
        "SettingsUpdate",
        "SettingsResponse",
        "PersonCreate",
        "PersonResponse",
        "NewsArticleCreate",
        "AdminNewsDetailResponse",
        "AboutUpdate",
        "AboutResponse",
        "DocumentCreate",
        "DocumentSaveResponse",
        "PersonalOverviewResponse",
        "ModelOverviewResponse",
        "ComputeResourcesResponse",
        "AgentSnapshotResponse",
        "ResearchOverviewResponse",
        "DataStatisticsResponse",
    }
    missing = expected_models - schemas
    assert not missing, f"OpenAPI 缺失核心 Schema: {missing}"


async def test_response_validation_error_returns_500_envelope(
    app: Any,
    client: httpx.AsyncClient,
) -> None:
    @app.get("/_test_broken_contract", response_model=dict[str, int])
    async def _broken() -> dict[str, str]:
        return {"count": "not-an-int"}

    resp = await client.get("/_test_broken_contract")
    assert resp.status_code == 500
    body = resp.json()
    assert body["code"] == "INTERNAL_ERROR"


async def test_openapi_tags_and_pydantic_422_validation(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    fake_redis: RedisHelper,
    test_settings: Settings,
) -> None:
    spec = (await client.get("/openapi.json")).json()
    path_tags = {
        tag
        for methods in spec.get("paths", {}).values()
        for op in methods.values()
        if isinstance(op, dict)
        for tag in op.get("tags", [])
    }
    assert {
        "auth",
        "config",
        "users",
        "news",
        "about",
        "documents",
        "personal",
        "web",
        "model",
        "compute",
        "agent",
        "research",
        "data",
    }.issubset(path_tags)

    user = await make_user(db_session, employee_no="E9001", role_code="admin", name="契约校验")
    read_headers, write_headers = await issue_auth_headers(fake_redis, user, test_settings)

    bad_page = await client.get("/api/v1/news?page=0")
    assert bad_page.status_code == 422
    assert bad_page.json()["code"] == "INVALID_PARAMETERS"

    bad_days = await client.get("/api/v1/model/overview?days=15", headers=read_headers)
    assert bad_days.status_code == 422

    bad_read = await client.get("/api/v1/messages?read=invalid", headers=read_headers)
    assert bad_read.status_code == 422

    bad_key_id = await client.post(
        "/api/v1/model/keys/not-a-number/reveal",
        headers=write_headers,
    )
    assert bad_key_id.status_code == 422

    about_put_params = {
        (p.get("in"), p.get("name"))
        for p in spec["paths"]["/api/v1/admin/about"]["put"].get("parameters", [])
    }
    assert ("header", "If-Match") in about_put_params

    platforms_get_params = {
        (p.get("in"), p.get("name"))
        for p in spec["paths"]["/api/v1/platforms"]["get"].get("parameters", [])
    }
    assert ("query", "refresh") in platforms_get_params
