"""Step 5 验收测试：NewAPI（令牌加密、F02 缓存隔离、F04/F05、密钥 403、CSV 与驾驶舱）。"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import select

from portal.core.crypto import TokenCipher
from portal.db.models import User, UserPlatformCredential
from tests.conftest import PortalClientTuple, login_as


async def test_newapi_credential_f02_cache_f04_f05_keys_csv_and_dashboard(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory, cfg, redis_helper = portal_client
    cfg.newapi_admin_token = "adm-tok"
    cfg.newapi_admin_user_id = "1"

    async with factory() as s:
        sadmin = User(employee_no="SA1", name="超管", role_code="super_admin", status="active")
        member = User(employee_no="E100", name="研究员", role_code="member", status="active")
        s.add_all([sadmin, member])
        await s.commit()

    calls: list[tuple[str, str, dict[str, list[str]], dict[str, str]]] = []
    personal_self_ok = True
    admin_log_401 = False
    reveal_status = 401
    orig_request = httpx.AsyncClient.request

    async def fake_request(
        _self: httpx.AsyncClient,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> httpx.Response:
        parsed = urlsplit(str(url))
        if parsed.netloc in ("", "portal.test"):
            return await orig_request(_self, method, url, **kwargs)
        qs = parse_qs(parsed.query)
        for k, v in (kwargs.get("params") or {}).items():
            qs[str(k)] = [str(v)]
        hdrs = {str(k).lower(): str(v) for k, v in (kwargs.get("headers") or {}).items()}
        calls.append((method, parsed.path, qs, hdrs))
        req = httpx.Request(method, str(url))

        if parsed.path == "/api/user/self":
            auth = hdrs.get("authorization", "")
            if auth == "Bearer u-tok-1" and not personal_self_ok:
                return httpx.Response(
                    401, json={"success": False, "message": "invalid token"}, request=req
                )
            if auth == "Bearer adm-tok":
                return httpx.Response(
                    200,
                    json={"success": True, "data": {"id": 1, "username": "root", "role": 100}},
                    request=req,
                )
            return httpx.Response(
                200,
                json={"success": True, "data": {"id": 88, "username": "E100", "quota": 500000}},
                request=req,
            )

        if parsed.path == "/api/user/search":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {"items": [{"id": 88, "username": "E100", "quota": 500000}]},
                },
                request=req,
            )

        if parsed.path == "/api/log/stat":
            return httpx.Response(
                200,
                json={"success": True, "data": {"quota": 1200, "rpm": 5, "tpm": 200}},
                request=req,
            )

        if parsed.path == "/api/data/":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": [
                        {
                            "created_at": 1764115200,
                            "model_name": "gpt-4o",
                            "count": 3,
                            "token_used": 600,
                            "quota": 300,
                        },
                        {
                            "created_at": 1764115200,
                            "model_name": "qwen-max",
                            "count": 2,
                            "token_used": 400,
                            "quota": 200,
                        },
                    ],
                },
                request=req,
            )

        if parsed.path == "/api/user/models":
            if hdrs.get("authorization") == "Bearer u-tok-1" and not personal_self_ok:
                return httpx.Response(
                    401, json={"success": False, "message": "token expired"}, request=req
                )
            return httpx.Response(200, json={"success": True, "data": ["gpt-4o"]}, request=req)

        if parsed.path == "/api/pricing":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "vendors": [{"id": 1, "name": "OpenAI"}],
                    "group_ratio": {"default": 1.0, "vip": 0.8},
                    "data": [
                        {
                            "model_name": "gpt-4o",
                            "vendor_id": 1,
                            "description": "omni",
                            "tags": "chat,vision",
                            "enable_groups": ["default"],
                            "model_ratio": 1.0,
                            "completion_ratio": 2.0,
                        },
                        {
                            "model_name": "qwen-max",
                            "vendor_id": 1,
                            "description": "qwen",
                            "tags": "chat",
                            "enable_groups": ["vip"],
                            "model_ratio": 0.5,
                            "completion_ratio": 1.0,
                        },
                    ],
                },
                request=req,
            )

        if parsed.path == "/api/log/":
            if admin_log_401:
                return httpx.Response(
                    401, json={"success": False, "message": "admin expired"}, request=req
                )
            mname = (qs.get("model_name") or [""])[0]
            if mname:
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": {
                            "total": 1,
                            "items": [
                                {
                                    "id": 9,
                                    "model_name": mname,
                                    "type": 2,
                                    "created_at": 1764115200,
                                    "token_name": "=cmd|' /C calc'!A0",
                                }
                            ],
                        },
                    },
                    request=req,
                )
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "total": 2,
                        "items": [
                            {
                                "id": 9,
                                "model_name": "gpt-4o",
                                "type": 2,
                                "created_at": 1764115200,
                                "token_name": "=cmd|' /C calc'!A0",
                            },
                            {
                                "id": 10,
                                "model_name": "qwen-max",
                                "type": 2,
                                "created_at": 1764115300,
                                "token_name": "normal-key",
                            },
                        ],
                    },
                },
                request=req,
            )

        if parsed.path == "/api/token/":
            if method == "POST":
                return httpx.Response(200, json={"success": True, "data": None}, request=req)
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "total": 1,
                        "items": [{"id": 7, "name": "k1", "key": "sk-secret123456"}],
                    },
                },
                request=req,
            )

        if parsed.path == "/api/token/7/key":
            body = (
                {"success": False, "message": "expired"}
                if reveal_status >= 400
                else {"success": True, "data": {"key": "sk-full-1234"}}
            )
            return httpx.Response(reveal_status, json=body, request=req)

        if parsed.path == "/api/perf-metrics/summary":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "summary": {"success_rate": 99.5, "avg_latency_ms": 320, "avg_tps": 42.1},
                        "models": [
                            {
                                "model_name": "gpt-4o",
                                "vendor": "OpenAI",
                                "avg_latency_ms": 320,
                                "success_rate": 99.5,
                            }
                        ],
                    },
                },
                request=req,
            )
        if parsed.path == "/api/rankings":
            return httpx.Response(
                200, json={"success": True, "data": {"models": []}}, request=req
            )
        if parsed.path == "/api/status":
            return httpx.Response(
                200, json={"success": True, "data": {"system_name": "NewAPI"}}, request=req
            )
        if parsed.path == "/api/notice":
            return httpx.Response(200, json={"success": True, "data": "公告"}, request=req)
        if parsed.path == "/api/uptime/status":
            return httpx.Response(200, json={"success": True, "data": []}, request=req)
        if parsed.path == "/api/log/self/export":
            ndjson = (
                '{"id":9,"model_name":"gpt-4o","type":2,"created_at":1764115200,'
                '"token_name":"=cmd|\' /C calc\'!A0"}\n'
                '{"success":true,"data":{"count":1}}\n'
            )
            return httpx.Response(200, text=ndjson, request=req)

        raise AssertionError(f"Unexpected upstream call: {method} {url}")

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)

    # 1. 保存个人 NewAPI 令牌并验证 Fernet 加密落库
    m_hdrs = await login_as(client, redis_helper, cfg, member)
    cred_resp = await client.post(
        "/api/v1/model/credential",
        headers=m_hdrs,
        json={"token": "u-tok-1"},
    )
    assert cred_resp.status_code == 200
    assert cred_resp.json()["data"]["configured"] is True

    async with factory() as s:
        cred_row = await s.scalar(
            select(UserPlatformCredential).where(UserPlatformCredential.user_id == member.id)
        )
        assert cred_row is not None
        assert cred_row.bound_origin == "https://llm.ai.izaas.cn"
        assert b"u-tok-1" not in cred_row.encrypted_secret.encode("utf-8")
        decrypted = TokenCipher(cfg.portal_secret_key).decrypt_text(cred_row.encrypted_secret)
        assert decrypted == "u-tok-1"

    # 2. F02 缓存隔离：切换 model 筛选不修改缓存中全量模型列表
    ov_all = await client.get("/api/v1/model/overview?days=7", headers=m_hdrs)
    ov_sub = await client.get("/api/v1/model/overview?days=7&model=gpt-4o", headers=m_hdrs)
    ov_all_2 = await client.get("/api/v1/model/overview?days=7", headers=m_hdrs)
    assert ov_all.status_code == 200 and ov_sub.status_code == 200
    assert len(ov_sub.json()["data"]["sections"]["daily"]["data"]["data"]) == 1
    assert len(ov_all_2.json()["data"]["sections"]["daily"]["data"]["data"]) == 2

    # 3. F04/F05 目录范围与个人令牌 401 回退公开目录
    cat_pricing = await client.get("/api/v1/model/catalog?catalog_scope=pricing", headers=m_hdrs)
    assert cat_pricing.status_code == 200
    assert [x["name"] for x in cat_pricing.json()["data"]["items"]] == ["gpt-4o", "qwen-max"]
    assert cat_pricing.json()["data"]["groups"][0]["name"] == "default"

    personal_self_ok = False
    cat_fallback = await client.get(
        "/api/v1/model/catalog?catalog_scope=available&refresh=1", headers=m_hdrs
    )
    assert cat_fallback.status_code == 200
    assert "个人令牌不可用" in cat_fallback.json()["data"]["message"]
    keys_degraded = await client.get("/api/v1/model/keys", headers=m_hdrs)
    assert keys_degraded.status_code == 200
    assert keys_degraded.json()["data"]["state"] == "not_connected"
    export_403 = await client.get("/api/v1/model/logs/export", headers=m_hdrs)
    assert export_403.status_code == 403
    personal_self_ok = True

    # 4. 密钥创建（字节上限校验）与明文揭示（401 映射为 403）
    bad_key = await client.post(
        "/api/v1/model/keys",
        headers=m_hdrs,
        json={"name": "中" * 17},
    )
    assert bad_key.status_code == 400
    ok_key = await client.post("/api/v1/model/keys", headers=m_hdrs, json={"name": "lab-key"})
    assert ok_key.status_code == 200
    assert ok_key.json()["data"]["name"] == "lab-key"

    key_list = await client.get("/api/v1/model/keys", headers=m_hdrs)
    assert key_list.status_code == 200
    assert "*" in key_list.json()["data"]["items"][0]["masked"]
    assert "key" not in key_list.json()["data"]["items"][0]

    reveal_403 = await client.post("/api/v1/model/keys/7/reveal", headers=m_hdrs)
    assert reveal_403.status_code == 403
    reveal_status = 200
    reveal_ok = await client.post("/api/v1/model/keys/7/reveal", headers=m_hdrs)
    assert reveal_ok.status_code == 200
    assert reveal_ok.json()["data"]["key"] == "sk-full-1234"
    assert any(m == "POST" and p == "/api/token/7/key" for m, p, _, _ in calls)

    # 5. CSV 导出防公式注入（BOM + 前缀引号）
    csv_resp = await client.get("/api/v1/model/logs/export", headers=m_hdrs)
    assert csv_resp.status_code == 200
    assert csv_resp.content.startswith(b"\xef\xbb\xbf")
    assert "'=cmd" in csv_resp.content.decode("utf-8")

    # 6. ModelView 驾驶舱平台级聚合
    sa_hdrs = await login_as(client, redis_helper, cfg, sadmin)
    dash = await client.get("/api/v1/dashboard/model?overview=platform&days=7", headers=sa_hdrs)
    assert dash.status_code == 200
    overview = dash.json()["data"]["overview"]
    assert overview["summary"]["success_rate"] == 99.5
    assert overview["tokens"]["total"] == 1000
    assert len(overview["trend"]) == 1

    pers_sa = await client.get("/api/v1/personal/overview?days=7", headers=sa_hdrs)
    assert pers_sa.status_code == 200
    assert pers_sa.json()["data"]["newapi"]["scope"] == "platform"

    admin_log_401 = True
    admin_logs_err = await client.get("/api/v1/model/logs", headers=sa_hdrs)
    assert admin_logs_err.status_code == 503


async def test_shared_http_client_does_not_persist_or_leak_cookies() -> None:
    """启用共享客户端时，上游 Set-Cookie 绝不写入共享 CookieJar 或串入后续请求。"""
    from portal.integrations import base as http_base

    seen_cookie_headers: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_cookie_headers.append((request.url.path, request.headers.get("cookie")))
        if request.url.path == "/api/user/login":
            return httpx.Response(
                200,
                json={"success": True, "data": {"id": 1, "role": 100}},
                headers={"Set-Cookie": "session=admin-secret-cookie; Path=/; HttpOnly"},
            )
        if request.url.path == "/console/api/login":
            return httpx.Response(
                200,
                json={"result": "success"},
                headers=[
                    ("Set-Cookie", "__Host-access_token=svc-tok; Path=/; Secure"),
                    ("Set-Cookie", "refresh_token=svc-refresh; Path=/; HttpOnly"),
                ],
            )
        return httpx.Response(200, json={"success": True, "data": {}})

    await http_base.close_http_client()
    http_base.init_http_client()
    try:
        shared = http_base._shared_client(True)
        shared._transport = httpx.MockTransport(handler)

        # 1. NewAPI 管理员登录返回 Set-Cookie，后续个人请求与公开请求均不得携带管理员 Cookie
        login_resp = await http_base.async_http_request(
            method="POST",
            url="https://llm.ai.izaas.cn/api/user/login",
            json_body={"username": "root", "password": "pw"},
        )
        assert login_resp.cookies.get("session") == "admin-secret-cookie"
        assert len(shared.cookies) == 0

        await http_base.async_http_request(
            method="GET",
            url="https://llm.ai.izaas.cn/api/user/self",
            headers={"Authorization": "Bearer user-tok", "New-Api-User": "88"},
        )
        await http_base.async_http_request(
            method="GET",
            url="https://llm.ai.izaas.cn/api/status",
        )

        # 2. Dify 服务登录返回多种 Set-Cookie，后续个人请求仅携带显式 Cookie，无 Cookie 请求为空
        await http_base.async_http_request(
            method="POST",
            url="https://dify.ai.izaas.cn/console/api/login",
            json_body={"email": "svc@test", "password": "pw"},
        )
        assert len(shared.cookies) == 0

        await http_base.async_http_request(
            method="GET",
            url="https://dify.ai.izaas.cn/console/api/apps/starred",
            cookies={"__Host-access_token": "user-tok", "__Host-csrf_token": "user-csrf"},
        )
        await http_base.async_http_request(
            method="GET",
            url="https://dify.ai.izaas.cn/console/api/bridge-consume",
        )

        assert seen_cookie_headers == [
            ("/api/user/login", None),
            ("/api/user/self", None),
            ("/api/status", None),
            ("/console/api/login", None),
            (
                "/console/api/apps/starred",
                "__Host-access_token=user-tok; __Host-csrf_token=user-csrf",
            ),
            ("/console/api/bridge-consume", None),
        ]
    finally:
        await http_base.close_http_client()


async def test_credential_origin_binding_blocks_old_token_and_disallowed_targets(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """切换平台地址后，未经放行的地址不可接收凭据，已放行的新地址不可沿用旧个人令牌。"""
    from portal.db.models import Platform

    client, factory, cfg, redis_helper = portal_client
    cfg.newapi_admin_token = "adm-tok"
    cfg.newapi_admin_user_id = "1"

    async with factory() as s:
        member = User(employee_no="E200", name="切源用户", role_code="member", status="active")
        s.add(member)
        await s.flush()
        cipher = TokenCipher(cfg.portal_secret_key)
        s.add(
            UserPlatformCredential(
                user_id=member.id,
                platform_code="newapi",
                external_user_id="88",
                bound_employee_no="E200",
                bound_origin="https://llm.ai.izaas.cn",
                encrypted_secret=cipher.encrypt_text("secret-prod-token"),
            )
        )
        await s.commit()

    sent_hosts: list[str] = []
    orig_request = httpx.AsyncClient.request

    async def spy_request(
        _self: httpx.AsyncClient,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> httpx.Response:
        parsed = urlsplit(str(url))
        if parsed.netloc in ("", "portal.test"):
            return await orig_request(_self, method, url, **kwargs)
        sent_hosts.append(parsed.netloc)
        return httpx.Response(500, json={"success": False}, request=httpx.Request(method, str(url)))

    monkeypatch.setattr(httpx.AsyncClient, "request", spy_request)
    hdrs = await login_as(client, redis_helper, cfg, member)

    # 1. 若数据库被改为未放行的测试地址，发时兜底拦截管理员与个人凭据，绝不发出 HTTP 请求
    async with factory() as s:
        plat = await s.scalar(select(Platform).where(Platform.code == "model"))
        assert plat is not None
        plat.base_url = "https://untrusted-test.local"
        await s.commit()

    blocked_export = await client.get("/api/v1/model/logs/export", headers=hdrs)
    assert blocked_export.status_code == 503
    blocked_ov = await client.get("/api/v1/model/overview?days=7", headers=hdrs)
    assert blocked_ov.status_code == 200
    assert blocked_ov.json()["data"]["account_state"] == "failed"
    assert sent_hosts == []

    # 2. 即使运维放行了新地址，旧 Origin 绑定的个人令牌也不会被发送到新地址
    cfg.allowed_credential_origins = "model=https://llm-v2.izaas.cn"
    async with factory() as s:
        plat = await s.scalar(select(Platform).where(Platform.code == "model"))
        assert plat is not None
        plat.base_url = "https://llm-v2.izaas.cn"
        await s.commit()

    cred_status = await client.get("/api/v1/model/credential", headers=hdrs)
    assert cred_status.status_code == 200
    assert cred_status.json()["data"]["configured"] is False

    rebind_needed = await client.get("/api/v1/model/logs/export", headers=hdrs)
    assert rebind_needed.status_code == 403
    assert sent_hosts == []


def test_newapi_simplecookie_session_extraction() -> None:
    """验证 SimpleCookie 解析多段 Set-Cookie 中的 session。"""
    from portal.integrations.newapi.service import _extract_session_cookie

    resp = httpx.Response(
        200,
        headers=[
            ("set-cookie", "theme=dark; Path=/"),
            ("set-cookie", "session=abc-123; Path=/; HttpOnly"),
        ],
        request=httpx.Request("POST", "https://llm.ai.izaas.cn/api/user/login"),
    )
    assert _extract_session_cookie(resp) == "session=abc-123"


async def test_newapi_pydantic_blank_rejection_and_base_helpers(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 NewAPI 空白入参 422、时间格式 Z 后缀与 GET 超时保留原始异常。"""
    from portal.integrations import base as integ_base

    assert integ_base.format_upstream_minute("2026-05-01T00:30:00Z") == "2026-05-01 08:30"

    client, factory, cfg, redis_helper = portal_client
    async with factory() as s:
        u = User(employee_no="N99", name="模型校验员", role_code="researcher", status="active")
        s.add(u)
        await s.commit()
    hdrs = await login_as(client, redis_helper, cfg, u)

    bad_cred = await client.post(
        "/api/v1/model/credential", headers=hdrs, json={"token": "   "}
    )
    assert bad_cred.status_code == 422

    bad_key = await client.post("/api/v1/model/keys", headers=hdrs, json={"name": "   "})
    assert bad_key.status_code == 422

    calls = 0

    async def _timeout_request(*args: Any, **kwargs: Any) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("read timeout")

    with monkeypatch.context() as mp:
        mp.setattr(httpx.AsyncClient, "request", _timeout_request)
        with pytest.raises(httpx.ReadTimeout):
            await integ_base.async_http_request(
                method="GET", url="https://llm.ai.izaas.cn/ping"
            )
    assert calls == 2

