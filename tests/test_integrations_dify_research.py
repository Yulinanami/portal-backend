"""Step 5 验收测试：Dify（个人会话隔离、单次 401 重试、实时收藏、局部失败）与科研数据接口。"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from portal.db.models import User
from tests.conftest import PortalClientTuple, login_as


async def test_dify_favorites_isolation_retry_and_partial_snapshot(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory, cfg, redis_helper = portal_client
    cfg.dify_session_endpoint = "http://bridge.local/dify/session"
    cfg.dify_session_secret = "sess-secret"

    async with factory() as s:
        user_a = User(employee_no="EMP-A", name="科研员A", role_code="member", status="active")
        user_b = User(employee_no="EMP-B", name="新用户B", role_code="member", status="active")
        s.add_all([user_a, user_b])
        await s.commit()

    a_starred: set[str] = {"app-draft"}
    datasets_broken = True
    star_post_attempts = 0
    orig_request = httpx.AsyncClient.request

    async def fake_request(
        _self: httpx.AsyncClient,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> httpx.Response:
        nonlocal star_post_attempts
        parsed = urlsplit(str(url))
        if parsed.netloc in ("", "portal.test"):
            return await orig_request(_self, method, url, **kwargs)
        qs = parse_qs(parsed.query)
        for k, v in (kwargs.get("params") or {}).items():
            qs[str(k)] = [str(v)]
        cookies = dict(kwargs.get("cookies") or {})
        raw_hdrs = kwargs.get("headers") or {}
        for hk, hv in raw_hdrs.items():
            if str(hk).lower() == "cookie":
                for part in str(hv).split(";"):
                    if "=" in part:
                        ck, cv = part.strip().split("=", 1)
                        cookies[ck.strip()] = cv.strip()
        req = httpx.Request(method, str(url))

        if parsed.path == "/dify/session":
            if qs.get("service") == ["1"]:
                return httpx.Response(
                    200,
                    json={"data": {"access_token": "svc-jwt", "csrf_token": "svc-csrf"}},
                    request=req,
                )
            emp = (qs.get("employee_no") or [""])[0]
            if emp == "EMP-B":
                return httpx.Response(404, json={"detail": "not found"}, request=req)
            return httpx.Response(
                200,
                json={"data": {"access_token": f"jwt-{emp}", "csrf_token": f"csrf-{emp}"}},
                request=req,
            )

        if parsed.path == "/console/api/workspaces/current/summary":
            return httpx.Response(
                200, json={"id": "ws-1", "name": "ZAAS", "role": "owner"}, request=req
            )

        if parsed.path == "/console/api/workspaces/current/model-providers":
            return httpx.Response(200, json={"data": []}, request=req)

        if parsed.path == "/console/api/apps":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "app-pub",
                            "name": "公开助手",
                            "mode": "chat",
                            "description": "published bot",
                            "is_starred": True,
                        }
                    ],
                    "has_more": False,
                    "total": 1,
                },
                request=req,
            )

        if parsed.path == "/console/api/apps/app-pub":
            return httpx.Response(
                200,
                json={
                    "id": "app-pub",
                    "mode": "chat",
                    "enable_site": True,
                    "site": {"code": "pub1"},
                },
                request=req,
            )

        if parsed.path == "/console/api/apps/app-pub/chat-conversations":
            return httpx.Response(200, json={"data": []}, request=req)

        if parsed.path == "/console/api/datasets":
            if datasets_broken:
                return httpx.Response(500, json={"message": "boom"}, request=req)
            return httpx.Response(
                200, json={"data": [], "has_more": False, "total": 0}, request=req
            )

        if parsed.path == "/console/api/apps/starred":
            assert cookies.get("__Host-access_token") != "svc-jwt"
            rows = [{"id": aid, "name": f"App-{aid}", "mode": "chat"} for aid in sorted(a_starred)]
            return httpx.Response(
                200,
                json={"data": rows, "has_more": False, "total": len(rows)},
                request=req,
            )

        if parsed.path.endswith("/star"):
            app_id = parsed.path.split("/")[-2]
            if method == "POST":
                star_post_attempts += 1
                if star_post_attempts == 1:
                    return httpx.Response(401, json={"message": "expired"}, request=req)
                a_starred.add(app_id)
                return httpx.Response(200, json={"result": "success"}, request=req)
            a_starred.discard(app_id)
            return httpx.Response(200, json={"result": "success"}, request=req)

        if parsed.path == "/console/api/explore/apps":
            return httpx.Response(
                200,
                json={
                    "categories": ["科研"],
                    "recommended_apps": [
                        {
                            "app_id": "tpl-1",
                            "categories": ["科研"],
                            "description": "demo",
                            "app": {"name": "模板1", "mode": "chat"},
                        }
                    ],
                },
                request=req,
            )

        raise AssertionError(f"Unexpected Dify URL: {method} {url}")

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)

    a_hdrs = await login_as(client, redis_helper, cfg, user_a)

    agents_resp = await client.get("/api/v1/agents?section=published", headers=a_hdrs)
    assert agents_resp.status_code == 200
    assert agents_resp.json()["data"]["items"][0]["is_starred"] is False

    snap_resp = await client.get("/api/v1/agents/snapshot", headers=a_hdrs)
    assert snap_resp.status_code == 200
    snap_data = snap_resp.json()["data"]
    assert snap_data["apps"]["state"] == "ready"
    assert snap_data["datasets"]["state"] == "failed"
    assert snap_data["model_ready"] is False
    target_id = snap_data["targets"]["app-pub"]

    fav_resp = await client.get("/api/v1/favorites", headers=a_hdrs)
    assert fav_resp.status_code == 200
    assert [x["agent_id"] for x in fav_resp.json()["data"]["items"]] == ["app-draft"]

    put_resp = await client.put(f"/api/v1/favorites/{target_id}", headers=a_hdrs)
    assert put_resp.status_code == 200
    assert star_post_attempts == 2
    assert {x["agent_id"] for x in put_resp.json()["data"]["items"]} == {"app-draft", "app-pub"}

    b_hdrs = await login_as(client, redis_helper, cfg, user_b)
    fav_b = await client.get("/api/v1/favorites", headers=b_hdrs)
    assert fav_b.status_code == 200
    assert fav_b.json()["data"]["items"] == []

    cfg.dify_session_endpoint = ""
    cfg.dify_sso_bridge = ""
    cfg.dify_console_email = "shared@example.test"
    cfg.dify_console_password = "shared-password"
    fav_503 = await client.get("/api/v1/favorites", headers=a_hdrs)
    assert fav_503.status_code == 503


async def test_research_not_connected_fallback_and_personal_overview_hooks(
    portal_client: PortalClientTuple,
) -> None:
    client, factory, cfg, redis_helper = portal_client
    cfg.research_token = ""
    cfg.datahub_token = ""

    async with factory() as s:
        member = User(employee_no="EMP-R", name="科研", role_code="member", status="active")
        s.add(member)
        await s.commit()

    hdrs = await login_as(client, redis_helper, cfg, member)

    res_ov = await client.get("/api/v1/research/overview", headers=hdrs)
    assert res_ov.status_code == 200
    ov_data = res_ov.json()["data"]
    assert ov_data["state"] == "not_connected"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", ov_data["as_of"])
    assert ov_data["frontend"]["research_usage"] == []

    data_stat = await client.get("/api/v1/data/statistics", headers=hdrs)
    assert data_stat.status_code == 200
    assert data_stat.json()["data"]["state"] == "not_connected"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", data_stat.json()["data"]["as_of"])

    pers = await client.get("/api/v1/personal/overview?days=7", headers=hdrs)
    assert pers.status_code == 200
    assert set(pers.json()["data"]) >= {"newapi", "dify", "research", "records"}


async def test_research_and_datahub_configured_integration_endpoints(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory, cfg, redis_helper = portal_client
    cfg.research_token = "res-tok"
    cfg.datahub_token = "data-tok"

    async with factory() as s:
        sadmin = User(employee_no=None, name="科研超管", role_code="super_admin", status="active")
        member = User(employee_no="EMP-R2", name="科研2", role_code="member", status="active")
        s.add_all([sadmin, member])
        await s.commit()

    recorded_qs: list[tuple[str, dict[str, list[str]]]] = []
    kp_fail = False
    early_cov = False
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
        req = httpx.Request(method, str(url))
        qs = parse_qs(parsed.query)
        for k, v in (kwargs.get("params") or {}).items():
            qs[str(k)] = [str(v)]
        recorded_qs.append((parsed.path, qs))
        hdrs = {str(k).lower(): str(v) for k, v in (kwargs.get("headers") or {}).items()}
        if parsed.netloc == "research.ai.izaas.cn":
            assert hdrs.get("authorization") == "Bearer res-tok"
            if parsed.path == "/integration/v1/research/statistics":
                cov_date = "2026-11-16" if early_cov else "2026-11-25"
                return httpx.Response(
                    200,
                    json={
                        "meta": {"as_of": "2026-11-26", "coverage_from": cov_date},
                        "overview": {
                            "literature": 12,
                            "compiled": 10,
                            "knowledge_pages": 1,
                            "pending": 2,
                        },
                        "daily": [
                            {
                                "date": "2026-11-25",
                                "added": 10,
                                "compiled": 9,
                                "completed_tasks": {"chart": 2},
                            },
                            {
                                "date": "2026-11-26",
                                "added": 12,
                                "compiled": 10,
                                "completed_tasks": {"chart": 5},
                            },
                        ],
                    },
                    request=req,
                )
            if parsed.path == "/integration/v1/research/literature":
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "literature_id": "p1",
                                "title": "水稻抗逆",
                                "source_channel": "pdf",
                                "compile_status": "compiled",
                                "updated_at": "2026-11-26",
                            }
                        ]
                    },
                    request=req,
                )
            if parsed.path == "/integration/v1/research/knowledge-pages":
                if kp_fail:
                    return httpx.Response(404, json={"detail": "not found"}, request=req)
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "knowledge_page_id": "kp-1",
                                "title": "稻瘟病专题",
                                "literature_ids": ["p1"],
                            }
                        ]
                    },
                    request=req,
                )
            if parsed.path == "/integration/v1/research/tasks":
                if qs.get("scope") != ["platform"]:
                    assert hdrs.get("x-on-behalf-of")
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "task_id": "rt-1",
                                "title": "方法学润色",
                                "capability": "polish",
                                "status": "succeeded",
                                "has_result": True,
                                "processed_items": 3,
                                "updated_at": "2026-11-26T10:00:00+08:00",
                            }
                        ]
                    },
                    request=req,
                )
        if parsed.netloc == "datahub.ai.izaas.cn":
            assert hdrs.get("authorization") == "Bearer data-tok"
            if parsed.path == "/integration/v1/data/statistics":
                return httpx.Response(
                    200,
                    json={
                        "meta": {"as_of": "2026-11-26", "coverage_from": "2026-11-25"},
                        "daily": [
                            {"date": "2026-11-24", "datasets": 0, "files": 0},
                            {"date": "2026-11-25", "datasets": 3, "files": 90},
                            {"date": "2026-11-26", "datasets": 4, "files": 120},
                        ],
                    },
                    request=req,
                )
            if parsed.path == "/integration/v1/data/activities":
                cur = (qs.get("cursor") or [""])[0]
                if not cur:
                    return httpx.Response(
                        200,
                        json={
                            "next_cursor": "p2",
                            "items": [
                                {
                                    "kind": "dataset_update",
                                    "occurred_at": "2026-11-26 10:00",
                                    "title": "表型库更新",
                                    "summary": "新增样本",
                                }
                            ],
                        },
                        request=req,
                    )
                return httpx.Response(
                    200,
                    json={
                        "next_cursor": None,
                        "items": [
                            {
                                "kind": "task_update",
                                "occurred_at": "2026-11-25 10:00",
                                "title": "标注批次完成",
                                "summary": "共 5 条",
                            }
                        ],
                    },
                    request=req,
                )
            if parsed.path == "/integration/v1/data/datasets":
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "dataset_id": "ds-1",
                                "name": "水稻表型库",
                                "type": "image",
                                "file_count": 1200,
                                "access_mode": "open",
                                "updated_at": "2026-11-26",
                            }
                        ]
                    },
                    request=req,
                )
            if parsed.path == "/integration/v1/data/tasks":
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "task_id": "dt-1",
                                "title": "表型标注",
                                "type": "annotation",
                                "status": "succeeded",
                                "has_result": True,
                                "processed_items": 5,
                                "updated_at": "2026-11-26T11:00:00+08:00",
                            }
                        ]
                    },
                    request=req,
                )
            if req.url.path == "/integration/v1/notifications":
                return httpx.Response(
                    200,
                    json={"items": [], "sync_cursor": ""},
                    request=req,
                )
        raise AssertionError(f"Unexpected integration URL: {method} {url}")

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)

    hdrs = await login_as(client, redis_helper, cfg, member)
    # 非管理员禁止传 scope=platform（S03 / F30）；非法 scope 返回 400
    for forbidden_url in (
        "/api/v1/research/overview?scope=platform",
        "/api/v1/dashboard/research?scope=platform",
        "/api/v1/data/statistics?scope=platform",
        "/api/v1/data/catalog?scope=platform",
        "/api/v1/personal/records?scope=platform",
        "/api/v1/personal/home?scope=platform",
    ):
        deny = await client.get(forbidden_url, headers=hdrs)
        assert deny.status_code == 403, forbidden_url
    bad_scope = await client.get("/api/v1/research/overview?scope=bad", headers=hdrs)
    assert bad_scope.status_code == 400

    r_ov = await client.get("/api/v1/research/overview?days=7", headers=hdrs)
    assert r_ov.status_code == 200
    r_data = r_ov.json()["data"]
    assert r_data["state"] == "ready"
    assert r_data["overview"]["literature"] == 12
    assert r_data["coverage_from"] == "2026-11-25"
    assert r_data["_meta"]["scope"] == "authorized"
    # coverage_from 之前断线为 None；之后累计转日增量差分（12-10=2, 5-2=3）
    snaps = {p["date"]: p for p in r_data["frontend"]["research_snapshots"]}
    assert snaps["2026-11-24"]["added"] is None
    assert snaps["2026-11-25"]["added"] == 10
    assert snaps["2026-11-26"]["added"] == 2
    assert snaps["2026-11-26"]["compiled"] == 1
    assert r_data["frontend"]["knowledge_pages"][0]["id"] == "kp-1"
    usage_last = [
        u for u in r_data["frontend"]["research_usage"]
        if u["date"] == "2026-11-26" and u["capability"] == "chart"
    ][0]
    assert usage_last["completed"] == 3

    d_stat = await client.get("/api/v1/data/statistics?days=7", headers=hdrs)
    assert d_stat.status_code == 200
    ds_data = d_stat.json()["data"]
    assert ds_data["state"] == "ready"
    assert ds_data["coverage_from"] == "2026-11-25"
    assert ds_data["daily"][0]["datasets"] is None
    assert ds_data["current"]["datasets"] == 4
    assert len(ds_data["events"]) == 2

    d_cat = await client.get("/api/v1/data/catalog", headers=hdrs)
    assert d_cat.status_code == 200
    assert d_cat.json()["data"]["items"][0]["name"] == "水稻表型库"
    cat_reqs = [q for path, q in recorded_qs if path == "/integration/v1/data/datasets"]
    assert cat_reqs[-1].get("status") == ["published"]

    # 本人办理记录与 personal/overview（research）始终走 scope=self + user=工号，owner 匹配本人 ID
    m_rec = await client.get("/api/v1/personal/records?refresh=1", headers=hdrs)
    assert m_rec.status_code == 200
    assert m_rec.json()["data"]["scope"] == "self"
    assert all(r["owner"] == str(member.id) for r in m_rec.json()["data"]["items"])
    task_reqs = [q for path, q in recorded_qs if path.endswith("/tasks")]
    assert task_reqs and all(
        q.get("scope") == ["self"] and q.get("user") == ["EMP-R2"] for q in task_reqs
    )

    # super_admin（无工号）概览/目录默认走 platform；个人中心严格维持 self 口径（防 422）
    recorded_qs.clear()
    early_cov = True
    kp_fail = True
    sa_hdrs = await login_as(client, redis_helper, cfg, sadmin)
    sa_res = await client.get("/api/v1/research/overview?days=7&refresh=1", headers=sa_hdrs)
    assert sa_res.status_code == 200
    assert sa_res.json()["data"]["_meta"]["scope"] == "platform"
    assert "knowledge_pages" in sa_res.json()["data"]["_meta"]["missing_fields"]
    sa_data = await client.get("/api/v1/data/statistics?days=7&refresh=1", headers=sa_hdrs)
    assert sa_data.status_code == 200
    assert sa_data.json()["data"]["_meta"]["scope"] == "platform"
    sa_stat_qs = [q for path, q in recorded_qs if path.endswith("/statistics")]
    assert all(q.get("scope") == ["platform"] and "from" in q and "to" in q for q in sa_stat_qs)
    res_stat_qs = [q for path, q in recorded_qs if path == "/integration/v1/research/statistics"]
    assert any(q.get("from") == ["2026-11-16"] for q in res_stat_qs)

    recorded_qs.clear()
    # 无工号的 super_admin 走全平台口径（不再因为无工号报 missing_employee_no）
    sa_rec = await client.get("/api/v1/personal/records?refresh=1", headers=sa_hdrs)
    assert sa_rec.status_code == 200
    assert sa_rec.json()["data"]["scope"] == "platform"
    assert sa_rec.json()["data"]["state"] == "ready"
    sa_plat = await client.get("/api/v1/personal/records?scope=platform", headers=sa_hdrs)
    assert sa_plat.status_code == 200
    sa_home = await client.get("/api/v1/personal/home?refresh=1", headers=sa_hdrs)
    assert sa_home.status_code == 200
    assert sa_home.json()["data"]["state"] == "ready"
    sa_pers = await client.get("/api/v1/personal/overview?days=7&refresh=1", headers=sa_hdrs)
    assert sa_pers.status_code == 200
    assert sa_pers.json()["data"]["actual_scope"] == "platform"
    assert sa_pers.json()["data"]["newapi"]["scope"] == "platform"
    assert sa_pers.json()["data"]["dify"]["scope"] == "authorized"
    assert sa_pers.json()["data"]["research"]["scope"] == "platform"
    assert sa_pers.json()["data"]["research"]["state"] == "ready"
    assert any(
        path.endswith("/tasks") and q.get("scope") == ["platform"]
        for path, q in recorded_qs
    )


async def test_datahub_catalog_truncated_preserves_upstream_total(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F07 后端侧：目录分页触及 max_pages 时保留上游 total 与 truncated 标记。"""
    client, factory, cfg, redis_helper = portal_client
    cfg.datahub_token = "data-tok-f07"

    async with factory() as s:
        member = User(employee_no="EMP-F07", name="目录员", role_code="member", status="active")
        s.add(member)
        await s.commit()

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
        cursor = (qs.get("cursor") or ["0"])[0]
        idx = int(cursor)
        req = httpx.Request(method, str(url))
        return httpx.Response(
            200,
            json={
                "total": 99,
                "next_cursor": str(idx + 1),
                "items": [
                    {
                        "dataset_id": f"ds-{idx}",
                        "name": f"数据集-{idx}",
                        "type": "image",
                        "file_count": 1,
                        "access_mode": "open",
                        "updated_at": "2026-11-26",
                    }
                ],
            },
            request=req,
        )

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)
    hdrs = await login_as(client, redis_helper, cfg, member)

    unfiltered = await client.get("/api/v1/data/catalog", headers=hdrs)
    assert unfiltered.status_code == 200
    assert unfiltered.json()["data"]["truncated"] is True
    assert unfiltered.json()["data"]["total"] == 99

    filtered = await client.get("/api/v1/data/catalog?q=数据集-0", headers=hdrs)
    assert filtered.status_code == 200
    assert filtered.json()["data"]["truncated"] is True
    assert filtered.json()["data"]["total"] == 1


async def test_dify_partial_sub_errors_and_failed_snapshot_model_ready(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 F19（会话/运行子接口失败不伪装为 ready）与 F29（快照异常时 model_ready=False）。"""
    client, factory, cfg, redis_helper = portal_client
    cfg.dify_session_endpoint = "http://bridge.local/dify/session"
    cfg.dify_session_secret = "sess-secret"

    async with factory() as s:
        user = User(employee_no="EMP-D19", name="智能体测试", role_code="member", status="active")
        s.add(user)
        await s.commit()

    apps_fail = False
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
        req = httpx.Request(method, str(url))
        if parsed.path == "/dify/session":
            return httpx.Response(
                200,
                json={"data": {"access_token": "svc-jwt", "csrf_token": "svc-csrf"}},
                request=req,
            )
        if parsed.path == "/console/api/apps" and apps_fail:
            return httpx.Response(500, json={"message": "apps down"}, request=req)
        if parsed.path == "/console/api/workspaces/current/summary":
            return httpx.Response(
                200, json={"id": "ws-1", "name": "ZAAS", "role": "owner"}, request=req
            )
        if parsed.path == "/console/api/workspaces/current/model-providers":
            return httpx.Response(200, json={"data": [{"provider": "openai"}]}, request=req)
        if parsed.path == "/console/api/apps":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "app-c", "name": "对话", "mode": "chat"},
                        {"id": "app-w", "name": "流程", "mode": "workflow"},
                    ],
                    "has_more": False,
                },
                request=req,
            )
        if parsed.path in ("/console/api/apps/app-c", "/console/api/apps/app-w"):
            return httpx.Response(
                200, json={"enable_site": True, "site": {"code": "x"}}, request=req
            )
        if parsed.path == "/console/api/apps/app-w/workflows/publish":
            return httpx.Response(200, json={"graph": {}}, request=req)
        if parsed.path == "/console/api/datasets":
            return httpx.Response(200, json={"data": [], "has_more": False}, request=req)
        if parsed.path.endswith("/chat-conversations") or parsed.path.endswith(
            "/workflow-app-logs"
        ):
            return httpx.Response(500, json={"message": "sub error"}, request=req)
        raise AssertionError(f"Unexpected Dify URL: {method} {url}")

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)
    hdrs = await login_as(client, redis_helper, cfg, user)

    snap_ok = await client.get("/api/v1/agents/snapshot", headers=hdrs)
    assert snap_ok.status_code == 200
    sdata = snap_ok.json()["data"]
    assert sdata["model_ready"] is True
    assert sdata["conversations"]["state"] == "failed"
    assert sdata["workflow_runs"]["state"] == "failed"

    apps_fail = True
    snap_fail = await client.get("/api/v1/agents/snapshot?refresh=1", headers=hdrs)
    assert snap_fail.status_code == 200
    assert snap_fail.json()["data"]["model_ready"] is False
    assert snap_fail.json()["data"]["apps"]["state"] == "failed"


async def test_dify_favorite_does_not_rebuild_or_invalidate_workspace_snapshot(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """修改个人收藏不得触发工作区快照重建，也不得删除工作区共享快照。"""
    from portal.db.models import ExternalAppRef
    from portal.integrations.base import ScopedUpstreamCache

    client, factory, cfg, redis_helper = portal_client
    cfg.dify_session_endpoint = "http://bridge.local/dify/session"
    cfg.dify_session_secret = "sess-secret"

    async with factory() as s:
        user = User(employee_no="EMP-FAV", name="收藏测试员", role_code="member", status="active")
        ref = ExternalAppRef(platform_code="dify", external_id="app-1")
        s.add_all([user, ref])
        await s.commit()
        ref_id = ref.id

    # 预热工作区共享快照缓存
    snap_key = ScopedUpstreamCache.build_key(
        "dify", "platform", "/console/snapshot", {"base": cfg.dify_base}
    )
    await redis_helper.set_json(
        snap_key,
        {
            "workspace": {"id": "ws-1", "name": "ZAAS", "role": "owner"},
            "apps": [
                {
                    "id": "app-1",
                    "name": "应用一",
                    "mode": "chat",
                    "enable_site": True,
                    "published": True,
                    "app_url": f"{cfg.dify_base}/chat/abc",
                    "is_starred": False,
                }
            ],
            "datasets": [],
            "conversations": [],
            "workflow_runs": [],
            "model_ready": True,
        },
        ttl_seconds=60,
    )

    starred: set[str] = set()
    called_paths: list[str] = []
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
        called_paths.append(parsed.path)
        req = httpx.Request(method, str(url))
        if parsed.path == "/dify/session":
            return httpx.Response(
                200,
                json={"data": {"access_token": "u-jwt", "csrf_token": "u-csrf"}},
                request=req,
            )
        if parsed.path == "/console/api/apps/starred":
            rows = [{"id": aid, "name": "应用一", "mode": "chat"} for aid in sorted(starred)]
            return httpx.Response(
                200,
                json={"data": rows, "has_more": False, "total": len(rows)},
                request=req,
            )
        if parsed.path == "/console/api/apps/app-1/star":
            if method == "POST":
                starred.add("app-1")
            else:
                starred.discard("app-1")
            return httpx.Response(200, json={"result": "success"}, request=req)
        if parsed.path == "/console/api/apps/app-1":
            return httpx.Response(
                200,
                json={"id": "app-1", "name": "应用一", "mode": "chat", "enable_site": True},
                request=req,
            )
        raise AssertionError(f"Should not trigger workspace rebuild URL: {method} {url}")

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)
    hdrs = await login_as(client, redis_helper, cfg, user)

    # 1. 热缓存场景：直接命中共享快照判定可见，不重建快照也不清快照，返回项保留补全的 app_url
    put_warm = await client.put(f"/api/v1/favorites/{ref_id}", headers=hdrs)
    assert put_warm.status_code == 200
    assert await redis_helper.get_json(snap_key) is not None
    items = put_warm.json()["data"]["items"]
    assert len(items) == 1 and items[0]["app_url"] == f"{cfg.dify_base}/chat/abc"
    assert "/console/api/workspaces/current/summary" not in called_paths
    assert "/console/api/datasets" not in called_paths

    # 2. 冷缓存场景：删除快照后再次收藏，只调用单应用详情接口，不触发整库快照重建
    starred.clear()
    await redis_helper.delete(snap_key)
    called_paths.clear()
    put_cold = await client.put(f"/api/v1/favorites/{ref_id}", headers=hdrs)
    assert put_cold.status_code == 200
    assert "/console/api/apps/app-1" in called_paths
    assert "/console/api/workspaces/current/summary" not in called_paths
    assert "/console/api/datasets" not in called_paths


async def test_db_session_released_before_external_upstream_http_call(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """外部聚合外呼前必须结束只读数据库事务，避免等待慢上游期间占用连接池。"""
    from sqlalchemy.ext.asyncio import AsyncSession

    from portal.integrations.research.service import fetch_overview

    _client, factory, cfg, redis_helper = portal_client
    cfg.research_token = "res-tok"

    async with factory() as s:
        user = User(employee_no="EMP-DB", name="连接测试", role_code="member", status="active")
        s.add(user)
        await s.commit()

    in_tx_during_http: list[bool] = []
    active_session: AsyncSession | None = None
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
        assert active_session is not None
        in_tx_during_http.append(active_session.in_transaction())
        req = httpx.Request(method, str(url))
        if parsed.path.endswith("/statistics"):
            return httpx.Response(
                200,
                json={"meta": {"as_of": "2026-11-28"}, "overview": {}, "daily": []},
                request=req,
            )
        return httpx.Response(200, json={"items": [], "total": 0}, request=req)

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)

    async with factory() as session:
        active_session = session
        res = await fetch_overview(
            session=session,
            user=user,
            scope="self",
            days=7,
            settings=cfg,
            redis_helper=redis_helper,
        )
        assert res["state"] == "ready"
        assert in_tx_during_http and all(v is False for v in in_tx_during_http)


async def test_dify_url_merge_and_origin_normalization(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 Dify 改用 httpx.URL 拼参及 normalize_origin 默认端口同源归一化。"""
    from portal.integrations.dify.service import DifyConsoleSessionClient

    _, _, cfg, redis_helper = portal_client
    seen_urls: list[str] = []

    async def fake_async_http_request(**kwargs: Any) -> httpx.Response:
        url = str(kwargs["url"])
        seen_urls.append(url)
        req = httpx.Request(str(kwargs["method"]), url)
        if "/session" in url:
            return httpx.Response(
                200,
                json={"data": {"access_token": "tok", "csrf_token": "csrf"}},
                request=req,
            )
        if url.endswith("/ticket"):
            return httpx.Response(
                200,
                json={"data": {"url": "https://dify.ai.izaas.cn:443/callback?ticket=1"}},
                request=req,
            )
        return httpx.Response(
            302,
            headers=[("set-cookie", "csrf_token=bridge-csrf; Path=/")],
            request=req,
        )

    monkeypatch.setattr(
        "portal.integrations.dify.service.async_http_request",
        fake_async_http_request,
    )
    dify_client = DifyConsoleSessionClient(
        base_url="https://dify.ai.izaas.cn",
        settings=cfg,
        redis_helper=redis_helper,
    )
    sess = await dify_client._login_via_session_endpoint(
        endpoint="https://dify.ai.izaas.cn/session?env=prod",
        secret="s",
        service=True,
    )
    assert sess["csrf"] == "csrf"
    assert seen_urls[-1].count("?") == 1
    qs = parse_qs(urlsplit(seen_urls[-1]).query)
    assert qs == {"env": ["prod"], "service": ["1"]}

    bridge_sess = await dify_client._login_via_bridge(
        bridge="https://dify.ai.izaas.cn/bridge",
        secret="s",
        payload={"service": True},
        label="测试桥",
    )
    assert bridge_sess["csrf"] == "bridge-csrf"
