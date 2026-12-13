"""外部平台集成适配测试：验证 NewAPI / AIStation / Dify / Research / DataHub 响应契约。"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from gmssl import sm2
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.config import Settings
from portal.core.redis import RedisHelper
from tests.conftest import issue_auth_headers, make_user


def _mock_sm2_pub_hex() -> str:
    priv = "00B9AB0B828FF68872F21A837FC303668428BB11F0D3D4A2A5F7273C5D88B372"
    dummy = sm2.CryptSM2(public_key="", private_key=priv)
    pub = dummy._kg(int(priv, 16), dummy.ecc_table["g"])
    return "04" + pub


@pytest.fixture
def patch_upstream(monkeypatch: pytest.MonkeyPatch) -> Any:
    def _install(responder: Any) -> None:
        async def _fake_http(**kwargs: Any) -> httpx.Response:
            resp = await responder(**kwargs)
            if not isinstance(resp, httpx.Response):
                return resp
            if getattr(resp, "_request", None) is None:
                resp.request = httpx.Request(
                    str(kwargs.get("method", "GET")).upper(),
                    str(kwargs.get("url", "https://mock.local/")),
                )
            return resp

        for mod in (
            "portal.services.integrations.base",
            "portal.services.integrations.newapi",
            "portal.services.integrations.dify",
            "portal.services.integrations.aistation_client",
        ):
            monkeypatch.setattr(f"{mod}.async_http_request", _fake_http)

    return _install


async def test_newapi_routes_without_meta_leak(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    fake_redis: RedisHelper,
    test_settings: Settings,
    patch_upstream: Any,
) -> None:
    user = await make_user(db_session, employee_no="E5001", name="模型测试员")
    read_headers, write_headers = await issue_auth_headers(fake_redis, user, test_settings)

    async def responder(**kwargs: Any) -> httpx.Response:
        url = str(kwargs["url"])
        method = str(kwargs.get("method", "GET")).upper()
        if url.endswith("/api/user/search"):
            return httpx.Response(
                200,
                json={"success": True, "data": {"items": [{"id": 88, "username": "E5001"}]}},
            )
        if url.endswith("/api/user/self"):
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "id": 88,
                        "username": "E5001",
                        "group": "default",
                        "quota": 1000,
                        "used_quota": 50,
                        "request_count": 3,
                    },
                },
            )
        if url.endswith("/api/user/models"):
            return httpx.Response(200, json={"success": True, "data": ["gpt-4o"]})
        if url.endswith("/api/pricing"):
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "vendors": [{"id": 1, "name": "OpenAI"}],
                    "group_ratio": {"default": 1},
                    "data": [
                        {
                            "model_name": "gpt-4o",
                            "description": "Omni",
                            "quota_type": 0,
                            "model_ratio": 2.5,
                            "completion_ratio": 4,
                            "enable_groups": ["default"],
                        }
                    ],
                },
            )
        if url.endswith("/api/log/stat"):
            return httpx.Response(200, json={"success": True, "data": {"quota": 10}})
        if url.endswith("/api/data/"):
            return httpx.Response(200, json={"success": True, "data": []})
        if url.endswith("/api/token/") and method == "GET":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "items": [{"id": 12, "name": "k1", "key": "sk-1234567890"}],
                        "total": 1,
                    },
                },
            )
        if url.endswith("/api/token/") and method == "POST":
            return httpx.Response(200, json={"success": True, "data": None})
        return httpx.Response(200, json={"success": True, "data": {}})

    patch_upstream(responder)

    bind = await client.post(
        "/api/v1/model/credential",
        headers=write_headers,
        json={"token": "na-personal-tok"},
    )
    assert bind.status_code == 200
    assert bind.json()["data"]["configured"] is True

    overview = await client.get("/api/v1/model/overview?days=7", headers=read_headers)
    assert overview.status_code == 200
    ov_json = overview.json()
    assert "_meta" not in ov_json["data"]
    assert ov_json["data"]["account_state"] == "ready"
    assert ov_json["meta"]["sources"] == ["newapi"]

    catalog = await client.get(
        "/api/v1/model/catalog?catalog_scope=available", headers=read_headers
    )
    assert catalog.status_code == 200
    cat_json = catalog.json()
    assert "_meta" not in cat_json["data"]
    assert cat_json["data"]["items"][0]["id"] == "gpt-4o"

    keys = await client.get("/api/v1/model/keys", headers=read_headers)
    assert keys.status_code == 200
    assert "_meta" not in keys.json()["data"]
    assert keys.json()["data"]["items"][0]["masked"].startswith("sk-1")


async def test_aistation_research_datahub_and_dify_contracts(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    fake_redis: RedisHelper,
    test_settings: Settings,
    patch_upstream: Any,
) -> None:
    user = await make_user(db_session, employee_no="E6001", name="科研全栈员")
    read_headers, write_headers = await issue_auth_headers(fake_redis, user, test_settings)
    pub_hex = _mock_sm2_pub_hex()

    async def responder(**kwargs: Any) -> httpx.Response:
        url = str(kwargs["url"])
        if "/api/idam/v1/security/secret" in url:
            return httpx.Response(200, json={"flag": True, "resData": pub_hex})
        if "/api/idam/v1/login" in url:
            return httpx.Response(200, json={"flag": True, "resData": {"token": "ai-tok"}})
        if "/northbound/v1/user" in url:
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "resData": {"data": [{"account": "E6001", "userId": "u6001"}], "total": 1},
                },
            )
        if "/iresource/v1/train" in url:
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "resData": {
                        "data": [
                            {
                                "id": "job-1",
                                "name": "train-1",
                                "status": "Running",
                                "userName": "E6001",
                            }
                        ],
                        "total": 1,
                    },
                },
            )
        if any(
            p in url
            for p in (
                "/iresource/v1/work-platform/",
                "/iresource/v1/workflows",
                "/appstore/v1/store/app_list",
            )
        ):
            return httpx.Response(200, json={"flag": True, "resData": {"data": [], "total": 0}})
        if "/imonitor/v1/report/task-statistics-info" in url:
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "resData": {"data": [{"gpuHour": 4.5, "cpuHour": 12.0}], "total": 1},
                },
            )
        if "/console/api/login" in url:
            return httpx.Response(
                200,
                content=json.dumps({"result": "success"}).encode(),
                headers={"Set-Cookie": "csrf_token=dify-csrf; Path=/"},
            )
        if "/console/api/workspaces/current/summary" in url:
            return httpx.Response(200, json={"id": "ws-1", "name": "默认工作区", "role": "owner"})
        if "/console/api/workspaces/current/model-providers" in url:
            return httpx.Response(200, json={"data": [{"provider": "openai"}]})
        if "/console/api/apps/app-1/chat-conversations" in url:
            return httpx.Response(200, json={"data": []})
        if "/console/api/apps/app-1" in url:
            return httpx.Response(
                200,
                json={
                    "id": "app-1",
                    "name": "育种助手",
                    "mode": "chat",
                    "enable_site": True,
                    "site": {"code": "abc"},
                },
            )
        if "/console/api/apps" in url:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "app-1", "name": "育种助手", "mode": "chat", "enable_site": True}
                    ],
                    "total": 1,
                    "has_more": False,
                },
            )
        if "/console/api/datasets" in url:
            return httpx.Response(200, json={"data": [], "total": 0, "has_more": False})
        if "/integration/v1/research/statistics" in url:
            return httpx.Response(
                200,
                json={
                    "meta": {"as_of": "2026-12-10", "coverage_from": "2026-12-01"},
                    "overview": {
                        "literature": 5,
                        "compiled": 4,
                        "knowledge_pages": 2,
                        "pending": 1,
                    },
                    "daily": [],
                    "processed_totals": {},
                    "source_distribution": {"pdf": 5},
                },
            )
        if any(
            p in url
            for p in (
                "/integration/v1/research/literature",
                "/integration/v1/research/knowledge-pages",
                "/integration/v1/research/tasks",
            )
        ):
            return httpx.Response(200, json={"items": [], "total": 0})
        if "/integration/v1/data/statistics" in url:
            return httpx.Response(
                200,
                json={
                    "meta": {"as_of": "2026-12-10"},
                    "daily": [
                        {
                            "date": "2026-12-10",
                            "datasets": 2,
                            "files": 10,
                            "pending": 1,
                            "annotation": 5,
                            "generation": 2,
                            "standardized_datasets": 1,
                        }
                    ],
                    "storage_bytes": 1024,
                },
            )
        if any(
            p in url
            for p in (
                "/integration/v1/data/activities",
                "/integration/v1/data/datasets",
                "/integration/v1/data/tasks",
            )
        ):
            return httpx.Response(200, json={"items": [], "total": 0})
        return httpx.Response(200, json={})

    patch_upstream(responder)

    comp = await client.get("/api/v1/personal/aistation?days=7", headers=read_headers)
    assert comp.status_code == 200
    assert "_meta" not in comp.json()["data"]
    assert comp.json()["data"]["usage"]["gpuHour"] == 4.5

    faq = await client.post(
        "/api/v1/compute/application/faqs/status/click",
        headers=write_headers,
    )
    assert faq.status_code == 200
    assert faq.json()["data"]["clicks"] == 1

    snap = await client.get("/api/v1/agents/snapshot", headers=read_headers)
    assert snap.status_code == 200
    assert "_meta" not in snap.json()["data"]
    assert snap.json()["data"]["apps"]["items"][0]["id"] == "app-1"

    res_ov = await client.get("/api/v1/research/overview?days=7", headers=read_headers)
    assert res_ov.status_code == 200
    assert "_meta" not in res_ov.json()["data"]
    assert res_ov.json()["data"]["overview"]["literature"] == 5

    data_stat = await client.get("/api/v1/data/statistics?days=7", headers=read_headers)
    assert data_stat.status_code == 200
    assert "_meta" not in data_stat.json()["data"]
    assert data_stat.json()["data"]["storage_bytes"] == 1024
