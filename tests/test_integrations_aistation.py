"""Step 5 验收测试：AIStation（SM2、F08/F09 全量续页、F10 时序合并、F11/F13/F14）。"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from portal.db.models import User
from portal.integrations.aistation.sm2 import AIStationError, sm2_encrypt_hex
from tests.conftest import PortalClientTuple, login_as

# SM2 国密标准基点 G（仅用于验证 gmssl C1C2C3 hex 加密输出，非生产秘钥）
_SM2_BASE_POINT_HEX = (
    "04"
    "32c4ae2c1f1981195f9904466a39c9948fe30bbff2660be1715a4589334c74c7"
    "bc3736a2f4f6779c59bdcee36b692153d0a9877cc62a474002df32e52139f0a0"
)


def test_sm2_c1c2c3_encrypt_output() -> None:
    cipher_hex = sm2_encrypt_hex(_SM2_BASE_POINT_HEX, "hello-aistation")
    assert len(cipher_hex) > 192
    assert all(c in "0123456789abcdefABCDEF" for c in cipher_hex)
    with pytest.raises(AIStationError):
        sm2_encrypt_hex("bad-hex", "msg")


async def test_aistation_pagination_merge_dashboard_and_scope_guards(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory, cfg, redis_helper = portal_client
    cfg.aistation_svc_user = "svc-ais"
    cfg.aistation_svc_password = "svc-password"
    cfg.aistation_ppu_type = "A800"

    async with factory() as s:
        admin = User(employee_no="AD1", name="算力管", role_code="admin", status="active")
        member = User(employee_no="EMP-2", name="算力员", role_code="member", status="active")
        no_emp = User(employee_no=None, name="无工号", role_code="member", status="active")
        s.add_all([admin, member, no_emp])
        await s.commit()

    metering_calls: list[dict[str, Any]] = []
    login_count = 0
    orig_request = httpx.AsyncClient.request

    async def fake_request(
        _self: httpx.AsyncClient,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> httpx.Response:
        nonlocal login_count
        parsed = urlsplit(str(url))
        if parsed.netloc in ("", "portal.test"):
            return await orig_request(_self, method, url, **kwargs)
        qs = parse_qs(parsed.query)
        for k, v in (kwargs.get("params") or {}).items():
            qs[str(k)] = [str(v)]
        req = httpx.Request(method, str(url))

        if parsed.path == "/api/idam/v1/security/secret":
            return httpx.Response(
                200, json={"flag": True, "resData": _SM2_BASE_POINT_HEX}, request=req
            )

        if parsed.path == "/api/idam/v1/login":
            login_count += 1
            return httpx.Response(
                200, json={"flag": True, "resData": {"token": "ais-tok-1"}}, request=req
            )

        if parsed.path == "/northbound/v1/user":
            acc = (qs.get("account") or [""])[0]
            rows = [{"userId": 202, "account": "EMP-2"}] if acc == "EMP-2" else []
            return httpx.Response(200, json={"flag": True, "resData": {"data": rows}}, request=req)

        if parsed.path == "/imonitor/v1/north-interface/node-info-latest":
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "resData": [
                        {
                            "hostName": "gpu-node-1",
                            "nodeIp": "10.0.1.10",
                            "status": "up",
                            "cpuUsage": 30,
                            "memUsage": 45,
                            "gpuUsed": 4,
                            "gpuTotal": 8,
                            "cpuUsed": 32,
                            "cpuTotal": 64,
                            "gpuData": [
                                {"uuid": "GPU-12345678", "utilizationGpu": 80, "gpuMemoryUsage": 50}
                            ],
                        }
                    ],
                },
                request=req,
            )

        if parsed.path == "/iresource/v1/node":
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "resData": {"data": [{"nodeName": "gpu-node-1", "cardType": "A800"}]},
                },
                request=req,
            )

        if parsed.path.startswith("/imonitor/v1/cluster/current-usage-"):
            return httpx.Response(200, json={"flag": True, "resData": {"ok": []}}, request=req)

        if parsed.path == "/imonitor/v1/report/task-statistics-info":
            page = int((qs.get("page") or ["1"])[0])
            start_ms = int((qs.get("startTime") or ["0"])[0])
            end_ms = int((qs.get("endTime") or ["0"])[0])
            metering_calls.append(
                {"page": page, "span_days": round((end_ms - start_ms) / 86400000)}
            )
            if page == 1:
                batch = [
                    {
                        "startTime": 1764115200000,
                        "gpuHour": 1.0,
                        "cpuHour": 2.0,
                        "userGroupName": "课题组A",
                    }
                    for _ in range(200)
                ]
                return httpx.Response(
                    200,
                    json={"flag": True, "resData": {"total": 201, "data": batch}},
                    request=req,
                )
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "resData": {
                        "total": 201,
                        "data": [
                            {
                                "startTime": 1764201600000,
                                "gpuHour": 5.0,
                                "cpuHour": 4.0,
                                "userGroupName": "课题组A",
                            }
                        ],
                    },
                },
                request=req,
            )

        if parsed.path == "/iresource/v1/train":
            page = int((qs.get("page") or ["1"])[0])
            if page == 1:
                batch = [
                    {
                        "id": f"tr-{i}",
                        "name": f"Train-{i}",
                        "status": "Running",
                        "userName": "EMP-2",
                        "createTime": 1764000000000 + i * 1000,
                        "updateTime": 1764000000000 + i * 1000,
                    }
                    for i in range(100)
                ]
                return httpx.Response(
                    200, json={"flag": True, "resData": {"total": 101, "data": batch}}, request=req
                )
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "resData": {
                        "total": 101,
                        "data": [
                            {
                                "id": "tr-top",
                                "name": "Train-Top",
                                "status": "Running",
                                "userName": "EMP-2",
                                "createTime": 1764200000000,
                                "updateTime": 1764200000000,
                            }
                        ],
                    },
                },
                request=req,
            )

        if parsed.path == "/iresource/v1/work-platform/base":
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "resData": {
                        "total": 1,
                        "data": [
                            {
                                "wpId": "dev-new",
                                "wpName": "Dev-Latest",
                                "status": "Running",
                                "userName": "EMP-2",
                                "createDateTime": "2026-11-26 12:00:00",
                            }
                        ],
                    },
                },
                request=req,
            )

        if parsed.path == "/iresource/v1/workflows":
            return httpx.Response(
                200, json={"flag": True, "resData": {"total": 0, "data": []}}, request=req
            )

        if parsed.path == "/iresource/v1/train/job-statistic-info":
            return httpx.Response(
                200,
                json={"flag": True, "resData": {"running": 3, "pending": 1, "unTerminatedNum": 4}},
                request=req,
            )

        if parsed.path == "/iresource/v1/train/unterminated-job":
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "resData": {"id": "tr-top", "name": "Train-Top", "status": "Running"},
                },
                request=req,
            )

        if parsed.path == "/iresource/v1/train/tr-top/read-log":
            return httpx.Response(
                200,
                json={"flag": True, "resData": {"logs": "epoch=1 loss=0.01\n", "total": 18}},
                request=req,
            )

        raise AssertionError(f"Unexpected AIStation URL: {method} {url}")

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)

    m_hdrs = await login_as(client, redis_helper, cfg, member)
    deny_res = await client.get("/api/v1/dashboard/resources", headers=m_hdrs)
    assert deny_res.status_code == 403

    a_hdrs = await login_as(client, redis_helper, cfg, admin)
    res_30 = await client.get("/api/v1/dashboard/resources?days=30", headers=a_hdrs)
    assert res_30.status_code == 200
    body_30 = res_30.json()["data"]
    assert body_30["dashboard"]["stats"]["running"] == 3
    assert body_30["dashboard"]["counts"]["training"] == 101
    assert any(c["span_days"] == 30 and c["page"] == 2 for c in metering_calls)
    assert body_30["as_of"]

    # 重新切回 member 会话 Cookie（login_as 会更新共享 AsyncClient Cookie）
    m_hdrs = await login_as(client, redis_helper, cfg, member)
    jobs_resp = await client.get("/api/v1/compute/jobs?page=1&page_size=5", headers=m_hdrs)
    assert jobs_resp.status_code == 200
    j_data = jobs_resp.json()["data"]
    assert j_data["total"] == 102
    assert j_data["items"][0]["id"] == "dev-new"

    log_train = await client.get("/api/v1/compute/jobs/tr-top/logs", headers=m_hdrs)
    assert log_train.status_code == 200
    assert "epoch=1" in log_train.json()["data"]["items"][0]

    log_dev = await client.get("/api/v1/compute/jobs/dev-new/logs", headers=m_hdrs)
    assert log_dev.status_code == 200
    assert log_dev.json()["data"]["state"] == "not_connected"
    assert "开发实例" in log_dev.json()["data"]["message"]

    pers_ok = await client.get("/api/v1/personal/aistation?days=7", headers=m_hdrs)
    assert pers_ok.status_code == 200
    assert pers_ok.json()["data"]["usage"]["gpuHour"] == pytest.approx(205.0)
    assert login_count == 1

    no_emp_hdrs = await login_as(client, redis_helper, cfg, no_emp)
    pers_deny = await client.get("/api/v1/personal/aistation", headers=no_emp_hdrs)
    assert pers_deny.status_code == 400


async def test_aistation_fixes_utc_kind_collision_owner_f13_and_f15(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 S05 去姓名碰撞、F10 UTC Z 解析、F11 同 ID 区分类型、F13/F08 与 F15 降级。"""
    import portal.integrations.aistation.client as ais_client_mod

    client, factory, cfg, redis_helper = portal_client
    cfg.aistation_svc_user = "svc-ais"
    cfg.aistation_svc_password = "svc-password"
    cfg.aistation_ppu_type = "A800"
    monkeypatch.setattr(ais_client_mod, "MAX_PAGINATION_PAGES", 2)

    async with factory() as s:
        admin = User(employee_no="AD2", name="算力管2", role_code="admin", status="active")
        member = User(employee_no="EMP-9", name="张伟", role_code="member", status="active")
        s.add_all([admin, member])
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
        req = httpx.Request(method, str(url))

        if parsed.path == "/api/idam/v1/security/secret":
            return httpx.Response(
                200, json={"flag": True, "resData": _SM2_BASE_POINT_HEX}, request=req
            )
        if parsed.path == "/api/idam/v1/login":
            return httpx.Response(
                200, json={"flag": True, "resData": {"token": "ais-tok-2"}}, request=req
            )
        if parsed.path == "/northbound/v1/user":
            return httpx.Response(
                200,
                json={"flag": True, "resData": {"data": [{"userId": 909, "account": "EMP-9"}]}},
                request=req,
            )
        if parsed.path == "/imonitor/v1/north-interface/node-info-latest":
            return httpx.Response(200, json={"flag": True, "resData": []}, request=req)
        if parsed.path == "/iresource/v1/node":
            return httpx.Response(200, json={"flag": True, "resData": {"data": []}}, request=req)
        if parsed.path.startswith("/imonitor/v1/cluster/current-usage-"):
            return httpx.Response(200, json={"flag": True, "resData": {"ok": []}}, request=req)
        if parsed.path == "/imonitor/v1/report/task-statistics-info":
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "resData": {
                        "total": 1,
                        "data": [
                            {
                                "startTime": 1764201600000,
                                "gpuHour": 8.0,
                                "userGroupName": "组1",
                            }
                        ],
                    },
                },
                request=req,
            )
        if parsed.path == "/iresource/v1/train/job-statistic-info":
            return httpx.Response(500, json={"flag": False, "errMessage": "down"}, request=req)
        if parsed.path == "/iresource/v1/train":
            page = int((qs.get("page") or ["1"])[0])
            batch = [
                {
                    "id": "dup-7" if (page == 1 and i == 0) else f"t-{page}-{i}",
                    "name": f"Train-{page}-{i}",
                    "status": "Running",
                    "userName": "EMP-9",
                    "createTime": "2026-11-26 11:00:00",
                    "updateTime": "2026-11-26 11:00:00",
                }
                for i in range(100)
            ]
            return httpx.Response(
                200, json={"flag": True, "resData": {"total": 300, "data": batch}}, request=req
            )
        if parsed.path == "/iresource/v1/work-platform/base":
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "resData": {
                        "total": 1,
                        "data": [
                            {
                                "wpId": "dev-cst",
                                "wpName": "Dev-CST",
                                "status": "Running",
                                "userName": "EMP-9",
                                "createDateTime": "2026-11-26 12:00:00",
                            }
                        ],
                    },
                },
                request=req,
            )
        if parsed.path == "/iresource/v1/workflows":
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "resData": {
                        "total": 1,
                        "data": [
                            {
                                "id": "dup-7",
                                "name": "Workflow-UTC",
                                "status": "Succeeded",
                                "userName": "EMP-9",
                                "createTime": "2026-11-26T04:30:00Z",
                            }
                        ],
                    },
                },
                request=req,
            )
        if parsed.path == "/appstore/v1/store/app_list":
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "resData": {
                        "total": 2,
                        "data": [
                            {
                                "appId": "svc-mine",
                                "appName": "我的服务",
                                "userId": 909,
                                "userName": "",
                            },
                            {
                                "appId": "svc-conflict-id",
                                "appName": "他人ID撞工号文本",
                                "userId": 888,
                                "userName": "EMP-9",
                            },
                            {
                                "appId": "svc-homonym",
                                "appName": "同名别人服务",
                                "userId": 888,
                                "userName": "张伟",
                            },
                        ],
                    },
                },
                request=req,
            )
        raise AssertionError(f"Unexpected URL: {method} {url}")

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)

    m_hdrs = await login_as(client, redis_helper, cfg, member)
    # 1. F10: 2026-11-26T04:30:00Z (= CST 12:30) 必须排在 12:00 前面
    jobs_res = await client.get("/api/v1/compute/jobs?page=1&page_size=5", headers=m_hdrs)
    assert jobs_res.status_code == 200
    assert jobs_res.json()["data"]["items"][0]["id"] == "dup-7"
    assert jobs_res.json()["data"]["items"][0]["kind"] == "工作流"
    assert jobs_res.json()["data"]["truncated"] is True

    # 2. F11: 同 ID 跨类型按 kind 精准命中，不返回 400
    wf_detail = await client.get("/api/v1/compute/jobs/dup-7?kind=workflow", headers=m_hdrs)
    assert wf_detail.status_code == 200
    assert wf_detail.json()["data"]["job"]["kind"] == "工作流"
    bad_kind = await client.get("/api/v1/compute/jobs/dup-7?kind=development", headers=m_hdrs)
    assert bad_kind.status_code == 400

    # 3. S05: 推理服务有明确 userId 时严禁回落文本放行；通过鉴真后 owner 兼容 Vue 过滤兜底为 emp
    svcs = await client.get("/api/v1/compute/services", headers=m_hdrs)
    assert svcs.status_code == 200
    assert [s["id"] for s in svcs.json()["data"]["items"]] == ["svc-mine"]
    assert svcs.json()["data"]["items"][0]["owner"] == "EMP-9"

    # 4. F13/F08 与 F15 (方案 A): 驾驶舱暴露子请求缺失与截断；部门排行诚实降级
    a_hdrs = await login_as(client, redis_helper, cfg, admin)
    dash = await client.get("/api/v1/dashboard/resources?days=7", headers=a_hdrs)
    assert dash.status_code == 200
    dash_missing = dash.json()["data"]["_meta"]["missing_fields"]
    assert "training_summary" in dash_missing
    assert "jobs_truncated" in dash_missing

    dept_rank = await client.get("/api/v1/dashboard/rankings?scope=department", headers=a_hdrs)
    assert dept_rank.status_code == 200
    assert dept_rank.json()["data"]["items"] == []
    assert "department_mapping" in dept_rank.json()["data"]["_meta"]["missing_fields"]

    grp_rank = await client.get("/api/v1/dashboard/rankings?scope=group", headers=a_hdrs)
    assert grp_rank.status_code == 200
    assert grp_rank.json()["data"]["items"][0]["name"] == "组1"
