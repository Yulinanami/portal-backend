"""回归测试：原仓库（2026-11-29 ~ 2026-12-12）同步到新后端的全部新特性与修复。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.auth.service import bind_sso_user, serialize_person, serialize_whoami
from portal.cli import run_bootstrap
from portal.core.config import Settings
from portal.core.constants import DEFAULT_NEWS_CATEGORIES, ROLES
from portal.db.models import (
    AuditLog,
    NewsArticle,
    NewsCategory,
    NotificationSyncCursor,
    Platform,
    User,
    UserAuthIdentity,
)
from portal.integrations.aistation.client import AsyncAIStationClient
from portal.modules.about.defaults import DEFAULT_INTRO
from tests.conftest import PortalClientTuple, login_as


async def test_sso_entries_login_page_newapi_login_and_about_defaults(
    portal_client: PortalClientTuple,
) -> None:
    client, factory, cfg, redis_helper = portal_client

    # SkillHub / MCPHub / Edu 单点入口修正
    r_skill = await client.get("/sso/skillhub")
    assert r_skill.status_code == 302
    assert r_skill.headers["location"] == "https://skill.ai.izaas.cn/oauth2/authorization/oidc"

    r_mcp = await client.get("/sso/mcphub")
    assert r_mcp.status_code == 302
    assert r_mcp.headers["location"] == "https://mcp.ai.izaas.cn/auto-oidc.html"

    r_edu = await client.get("/sso/edu")
    assert r_edu.status_code == 302
    assert r_edu.headers["location"] == "https://edu.ai.izaas.cn/api/api/v1/auth/oidc/login"

    # /start 隐藏管理员登录按钮，但 /admin-login 直达路由仍可用
    r_start = await client.get("/start")
    assert r_start.status_code == 200
    assert "/admin-login" not in r_start.text
    r_admin_page = await client.get("/admin-login")
    assert r_admin_page.status_code == 200

    # newapi_login 跟随系统配置保存的模型服务地址，忽略静态 NEWAPI_ADMIN_LOGIN_URL
    cfg.newapi_admin_login_url = "http://192.168.200.136:3001/sign-in"
    async with factory() as s:
        model_plat = await s.scalar(select(Platform).where(Platform.code == "model"))
        assert model_plat is not None
        model_plat.base_url = "https://llm-custom.ai.izaas.cn"
        sadmin = User(employee_no=None, name="超管", role_code="super_admin", status="active")
        s.add(sadmin)
        await s.commit()
    headers = await login_as(client, redis_helper, cfg, sadmin)
    boot = await client.get("/api/v1/frontend-bootstrap", headers=headers)
    assert boot.status_code == 200
    assert boot.json()["data"]["data"]["newapi_login"] == "https://llm-custom.ai.izaas.cn/sign-in"

    # 中心概况默认文案已同步为最新定稿
    assert "浙江省农业科学院农业人工智能创新中心" in DEFAULT_INTRO
    assert "浙里良田" in DEFAULT_INTRO


async def test_roles_job_title_mapping_and_unique_local_super_admin(
    db_session: AsyncSession,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "visitor" not in ROLES
    assert list(ROLES) == ["super_admin", "admin", "department_lead", "group_lead", "researcher"]

    # 1. 多职务编号映射取高权限角色（A110 -> department_lead, R210 -> group_lead）
    u_dept = await bind_sso_user(
        db_session,
        auth_type="oidc",
        claims={
            "issuer": "https://msso-bridge.izaas.cn",
            "subject": "sub-dept",
            "employee": "E1001",
            "name": "部门主管",
            "job_title_codes": ["R210", "A110"],
        },
        settings=test_settings,
    )
    assert u_dept.role_code == "department_lead"
    assert u_dept.job_title_code == "R210,A110"
    p_view = serialize_person(u_dept)
    assert p_view["job_title_codes"] == ["R210", "A110"]
    assert p_view["job_title"] == "研究所-研究室主任、部门-部长"
    w_view = serialize_whoami(u_dept)
    assert w_view["job_title"] == "研究所-研究室主任、部门-部长"

    # 2. P010 映射 admin；后续去掉职务编号时已有 admin 不降级
    u_admin = await bind_sso_user(
        db_session,
        auth_type="oidc",
        claims={
            "issuer": "https://msso-bridge.izaas.cn",
            "subject": "sub-admin",
            "employee": "E1002",
            "name": "院领导",
            "job_title_code": "P010",
        },
        settings=test_settings,
    )
    assert u_admin.role_code == "admin"
    u_admin_again = await bind_sso_user(
        db_session,
        auth_type="oidc",
        claims={
            "issuer": "https://msso-bridge.izaas.cn",
            "subject": "sub-admin",
            "employee": "E1002",
            "name": "院领导",
        },
        settings=test_settings,
    )
    assert u_admin_again.role_code == "admin"

    # 3. 本地密码管理员维护为唯一 super_admin，改名时原地复用不建重号
    monkeypatch.setenv("PORTAL_ADMIN_USERNAME", "root_one")
    monkeypatch.setenv("PORTAL_ADMIN_PASSWORD", "SecretPass#01")
    await run_bootstrap(db_session, Settings())
    monkeypatch.setenv("PORTAL_ADMIN_USERNAME", "root_two")
    monkeypatch.setenv("PORTAL_ADMIN_PASSWORD", "SecretPass#02")
    await run_bootstrap(db_session, Settings())

    local_ids = list(
        (
            await db_session.scalars(
                select(UserAuthIdentity).where(UserAuthIdentity.auth_type == "local_password")
            )
        ).all()
    )
    assert len(local_ids) == 1
    assert local_ids[0].username == "root_two"
    owner = await db_session.get(User, local_ids[0].user_id)
    assert owner is not None and owner.role_code == "super_admin"


async def test_audit_log_isolation_and_super_admin_platform_scope(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory, cfg, redis_helper = portal_client
    cfg.research_token = "res-tok"
    cfg.datahub_token = "dh-tok"

    async with factory() as s:
        member = User(employee_no="U10", name="科研员", role_code="researcher", status="active")
        sadmin = User(employee_no=None, name="本地超管", role_code="super_admin", status="active")
        s.add_all([member, sadmin])
        await s.flush()
        s.add(
            AuditLog(
                actor_user_id=member.id,
                actor_name=member.name,
                action="member.op",
                object_type="doc",
                object_id="1",
                result="success",
                request_id="req-m",
                ip="127.0.0.1",
                detail={},
            )
        )
        await s.commit()

    # 普通用户访问 scope=audit 返回 403
    m_hdrs = await login_as(client, redis_helper, cfg, member)
    deny_audit = await client.get("/api/v1/operation-logs?scope=audit", headers=m_hdrs)
    assert deny_audit.status_code == 403

    # 无工号的本地 super_admin 访问 personal/records 与 overview 走 scope=platform，并透传 url
    seen_params: list[tuple[str, dict[str, str]]] = []
    orig_request = httpx.AsyncClient.request

    async def fake_request(
        _self: httpx.AsyncClient,
        method: str,
        url: str | httpx.URL,
        **kwargs: Any,
    ) -> httpx.Response:
        target = str(url)
        if not target.startswith(("http://", "https://")) or target.startswith(
            "https://portal.test"
        ):
            return await orig_request(_self, method, url, **kwargs)
        req = httpx.Request(method, target, params=kwargs.get("params"))
        seen_params.append((req.url.path, dict(req.url.params)))
        if req.url.path == "/integration/v1/research/tasks":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "task_id": "rt-p1",
                            "title": "全平台文献分析",
                            "capability": "analysis",
                            "status": "succeeded",
                            "has_result": True,
                            "processed_items": 2,
                            "updated_at": "2026-12-10T10:00:00+08:00",
                            "detail_url": "https://research.ai.izaas.cn/tasks/rt-p1",
                        }
                    ]
                },
                request=req,
            )
        if req.url.path == "/integration/v1/data/tasks":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "task_id": "dt-p1",
                            "title": "全平台清洗",
                            "type": "clean",
                            "status": "succeeded",
                            "has_result": True,
                            "processed_items": 9,
                            "updated_at": "2026-12-10T11:00:00+08:00",
                            "detail_url": "https://datahub.ai.izaas.cn/tasks/dt-p1",
                        }
                    ]
                },
                request=req,
            )
        if req.url.path == "/integration/v1/data/datasets":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "dataset_id": "ds-1",
                            "name": "水稻数据集",
                            "type": "image",
                            "access_mode": "approval",
                            "detail_url": "https://datahub.ai.izaas.cn/datasets/ds-1",
                            "apply_url": "https://datahub.ai.izaas.cn/datasets/ds-1/apply",
                        }
                    ]
                },
                request=req,
            )
        raise AssertionError(f"Unexpected URL: {method} {target}")

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)
    sa_hdrs = await login_as(client, redis_helper, cfg, sadmin)

    recs = await client.get("/api/v1/personal/records", headers=sa_hdrs)
    assert recs.status_code == 200
    rdata = recs.json()["data"]
    assert rdata["scope"] == "platform"
    assert len(rdata["items"]) == 2
    assert {item["url"] for item in rdata["items"]} == {
        "https://research.ai.izaas.cn/tasks/rt-p1",
        "https://datahub.ai.izaas.cn/tasks/dt-p1",
    }
    assert ("/integration/v1/research/tasks", {"scope": "platform", "limit": "100"}) in seen_params
    assert ("/integration/v1/data/tasks", {"scope": "platform", "limit": "100"}) in seen_params

    ov = await client.get("/api/v1/personal/overview", headers=sa_hdrs)
    assert ov.status_code == 200
    assert ov.json()["data"]["actual_scope"] == "platform"
    assert ov.json()["data"]["research"]["scope"] == "platform"

    cat = await client.get("/api/v1/data/catalog", headers=sa_hdrs)
    assert cat.status_code == 200
    ds = cat.json()["data"]["items"][0]
    assert ds["url"] == "https://datahub.ai.izaas.cn/datasets/ds-1"
    assert ds["apply_url"] == "https://datahub.ai.izaas.cn/datasets/ds-1/apply"


async def test_live_notification_incremental_sync_and_read_preservation(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory, cfg, redis_helper = portal_client
    cfg.datahub_token = "dh-tok"
    cfg.research_token = "res-tok"

    async with factory() as s:
        u = User(employee_no="N88", name="通知用户", role_code="researcher", status="active")
        s.add(u)
        await s.commit()

    calls: list[tuple[str, dict[str, str]]] = []
    orig_request = httpx.AsyncClient.request

    async def fake_request(
        _self: httpx.AsyncClient,
        method: str,
        url: str | httpx.URL,
        **kwargs: Any,
    ) -> httpx.Response:
        target = str(url)
        if not target.startswith(("http://", "https://")) or target.startswith(
            "https://portal.test"
        ):
            return await orig_request(_self, method, url, **kwargs)
        req = httpx.Request(method, target, params=kwargs.get("params"))
        calls.append((req.url.host, dict(req.url.params)))
        if req.url.host == "datahub.ai.izaas.cn":
            if req.url.params.get("since") == "cur-d1":
                return httpx.Response(200, json={"items": [], "sync_cursor": "cur-d2"}, request=req)
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "event_id": "evt-d1",
                            "kind": "usage_request",
                            "title": "数据使用申请待审批",
                            "description": "请前往数据加工平台处理",
                            "object_id": "req-1",
                            "business_status": "pending",
                            "detail_url": "https://datahub.ai.izaas.cn/requests/1",
                            "occurred_at": "2026-12-08T09:00:00+08:00",
                        }
                    ],
                    "sync_cursor": "cur-d1",
                },
                request=req,
            )
        if req.url.host == "research.ai.izaas.cn":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "event_id": "evt-r1",
                            "kind": "task_success",
                            "title": "文献分析完成",
                            "description": "结果已生成",
                            "occurred_at": "2026-12-08T10:00:00+08:00",
                        }
                    ],
                    "sync_cursor": "cur-r1",
                },
                request=req,
            )
        raise AssertionError(f"Unexpected URL: {target}")

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)
    hdrs = await login_as(client, redis_helper, cfg, u)

    r1 = await client.get("/api/v1/messages", headers=hdrs)
    assert r1.status_code == 200
    mdata = r1.json()["data"]
    assert mdata["total"] == 2
    assert mdata["unread"] == 2
    first_id = mdata["items"][0]["id"]

    # 标记第一条已读后，再次强制刷新同步（传 since=cur-d1），已读状态应保留且游标递增
    await client.post(f"/api/v1/messages/{first_id}/read", headers=hdrs)
    r2 = await client.get("/api/v1/messages?refresh=1", headers=hdrs)
    assert r2.status_code == 200
    assert r2.json()["data"]["unread"] == 1
    assert any(p.get("since") == "cur-d1" for host, p in calls if host == "datahub.ai.izaas.cn")

    async with factory() as s:
        cnt = await s.scalar(select(func.count(NotificationSyncCursor.id)))
        assert cnt == 2


async def test_compute_application_guidance_and_faq_clicks(
    portal_client: PortalClientTuple,
) -> None:
    client, factory, cfg, redis_helper = portal_client
    cfg.compute_application_oa_url = "https://oa.zaas.ac.cn/compute"
    cfg.compute_application_review_sla = "1个工作日"

    async with factory() as s:
        u = User(employee_no="C01", name="算力申请者", role_code="researcher", status="active")
        s.add(u)
        await s.commit()
    hdrs = await login_as(client, redis_helper, cfg, u)

    g1 = await client.get("/api/v1/compute/application", headers=hdrs)
    assert g1.status_code == 200
    body = g1.json()["data"]
    assert body["oa_url"] == "https://oa.zaas.ac.cn/compute"
    assert body["deadlines"]["review"] == "1个工作日"
    assert len(body["faqs"]) == 8

    # 连续点击 estimate 两次，应置顶并递增计数；未知问题报 404
    c1 = await client.post("/api/v1/compute/application/faqs/estimate/click", headers=hdrs)
    c2 = await client.post("/api/v1/compute/application/faqs/estimate/click", headers=hdrs)
    assert c1.status_code == 200 and c1.json()["data"]["clicks"] == 1
    assert c2.status_code == 200 and c2.json()["data"]["clicks"] == 2
    assert (
        await client.post("/api/v1/compute/application/faqs/not-exist/click", headers=hdrs)
    ).status_code == 404

    g2 = await client.get("/api/v1/compute/application", headers=hdrs)
    assert g2.json()["data"]["faqs"][0]["id"] == "estimate"
    assert g2.json()["data"]["faqs"][0]["clicks"] == 2


async def test_aistation_pagination_dev_status_inference_detail_and_date_range(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory, cfg, redis_helper = portal_client

    async with factory() as s:
        member = User(employee_no="E001", name="张三", role_code="researcher", status="active")
        sadmin = User(employee_no=None, name="超管", role_code="super_admin", status="active")
        s.add_all([member, sadmin])
        await s.commit()

    captured_cost_params: list[dict[str, Any]] = []

    async def fake_api(
        self: AsyncAIStationClient,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        retry: bool = True,
    ) -> Any:
        params = params or {}
        if path == "/northbound/v1/user":
            return {"data": [{"account": "E001", "userId": "uid-1"}]}
        if path == "/iresource/v1/train":
            # 模拟上游强制单页仅返回 15 条但 total=25，验证按 total 翻页不漏记录
            page = int(params.get("page") or 1)
            if page == 1:
                return {
                    "total": 25,
                    "data": [
                        {
                            "jobId": f"job-{i}",
                            "jobName": f"训练-{i}",
                            "status": "RUNNING",
                            "userName": "E001",
                            "updateTime": 1730000000000 + i * 1000,
                        }
                        for i in range(1, 16)
                    ],
                }
            return {
                "total": 25,
                "data": [
                    {
                        "jobId": f"job-{i}",
                        "jobName": f"训练-{i}",
                        "status": "SUCCEEDED",
                        "userName": "E001",
                        "updateTime": 1730000000000 + i * 1000,
                    }
                    for i in range(16, 26)
                ],
            }
        if path == "/iresource/v1/work-platform/base":
            return {
                "total": 1,
                "data": [
                    {
                        "wpId": "wp-1",
                        "wpName": "JupyterLab",
                        "userName": "E001",
                        "status": "",
                        "createDateTime": 1730000050000,
                    }
                ],
            }
        if path == "/iresource/v1/work-platform/status":
            return {
                "total": 1,
                "data": [{"wpId": "wp-1", "wpStatus": "Running", "runTime": 3720}],
            }
        if path == "/iresource/v1/workflows":
            return {"total": 0, "data": []}
        if path == "/appstore/v1/store/app_list":
            return {
                "total": 1,
                "data": [
                    {
                        "appId": "svc-1",
                        "appName": "推理服务A",
                        "userName": "E001",
                        "deploy": "Running",
                    }
                ],
            }
        if path == "/iresource/v1/train/job-statistic-info":
            return {"running": 15, "pending": 0, "unTerminatedNum": 15}
        if path == "/imonitor/v1/north-interface/node-info-latest":
            return [{"hostName": "gpu-01", "status": "up", "gpuData": []}]
        if path == "/iresource/v1/node":
            return {"data": []}
        if path == "/imonitor/v1/north-interface/card-model":
            return []
        if path == "/imonitor/v1/report/task-statistics-info":
            captured_cost_params.append(dict(params))
            return {
                "total": 1,
                "data": [{"userGroupName": "信息所", "gpuHour": 12.5, "cpuHour": 4}],
            }
        if path == "/iresource/v1/train/unterminated-job":
            jid = str(params.get("id") or "")
            if jid == "extra-own":
                return {"jobId": "extra-own", "jobName": "直查本人任务", "userName": "E001"}
            if jid == "other-user":
                return {"jobId": "other-user", "jobName": "别人任务", "userName": "E999"}
            return {}
        return {}

    monkeypatch.setattr(AsyncAIStationClient, "api", fake_api)

    m_hdrs = await login_as(client, redis_helper, cfg, member)

    # 1. compute/overview：合并开发实例状态+运行时长，且包含真实推理服务计数与列表
    ov = await client.get("/api/v1/compute/overview", headers=m_hdrs)
    assert ov.status_code == 200
    ov_data = ov.json()["data"]
    assert ov_data["counts"]["training"] == 25
    assert ov_data["counts"]["development"] == 1
    assert ov_data["counts"]["inference"] == 1
    assert len(ov_data["frontend"]["compute_services"]) == 1
    dev_row = next(j for j in ov_data["jobs"] if j["kind"] == "开发实例")
    assert dev_row["state"] == "运行中"
    assert dev_row["runtime"] == "1小时2分"

    # 2. 详情直查：列表未命中时，本人任务直查成功，他人任务返回 404
    own_detail = await client.get("/api/v1/compute/jobs/extra-own", headers=m_hdrs)
    assert own_detail.status_code == 200
    assert own_detail.json()["data"]["job"]["name"] == "直查本人任务"
    other_detail = await client.get("/api/v1/compute/jobs/other-user", headers=m_hdrs)
    assert other_detail.status_code == 404

    # 3. personal/aistation 支持 from/to 自定义范围；参数不合法返回 400
    bad_range = await client.get("/api/v1/personal/aistation?from=2026-12-10", headers=m_hdrs)
    assert bad_range.status_code == 400
    ok_range = await client.get(
        "/api/v1/personal/aistation?from=2026-12-01&to=2026-12-12", headers=m_hdrs
    )
    assert ok_range.status_code == 200
    assert ok_range.json()["data"]["usage"]["period"] == "2026-12-01 至 2026-12-12"
    assert ok_range.json()["data"]["usage"]["gpuHour"] == 12.5

    # 4. 超管无工号访问 personal/aistation 走全平台口径，且驾驶舱返回全部 26 条任务不截断
    sa_hdrs = await login_as(client, redis_helper, cfg, sadmin)
    sa_personal = await client.get("/api/v1/personal/aistation?days=7", headers=sa_hdrs)
    assert sa_personal.status_code == 200
    assert sa_personal.json()["data"]["_meta"]["scope"] == "platform"
    assert sa_personal.json()["data"]["usage"]["gpuHour"] == 12.5

    dash = await client.get("/api/v1/dashboard/resources?days=7", headers=sa_hdrs)
    assert dash.status_code == 200
    assert len(dash.json()["data"]["dashboard"]["jobs"]) == 26


async def test_archived_news_redirect_version_and_client_logs(
    portal_client: PortalClientTuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory, cfg, _ = portal_client
    assert [code for code, _, _ in DEFAULT_NEWS_CATEGORIES] == [
        "notice",
        "training",
        "activity",
        "info",
    ]

    # 准备一条曾发布后下线的通知 + 一条从未发布的草稿
    async with factory() as s:
        cat = await s.scalar(select(NewsCategory).where(NewsCategory.code == "notice"))
        assert cat is not None
        archived = NewsArticle(
            category_id=cat.id,
            title="已下线公告",
            summary="旧公告",
            body_markdown="正文",
            status="offline",
            published_at=datetime(2026, 12, 1, 8, 0, 0),
        )
        draft = NewsArticle(
            category_id=cat.id,
            title="纯草稿",
            summary="草稿",
            body_markdown="正文",
            status="draft",
            published_at=None,
        )
        s.add_all([archived, draft])
        await s.commit()
        archived_id, draft_id = archived.id, draft.id

    # 已归档文章返回 200 + 跳转标记，且 /news/{id} 页面壳也返回 200；纯草稿仍 404
    r_arch = await client.get(f"/api/v1/news/{archived_id}")
    assert r_arch.status_code == 200
    assert r_arch.json()["data"] == {"redirect": "/news", "reason": "archived"}
    assert (await client.get(f"/news/{archived_id}")).status_code == 200
    assert (await client.get(f"/api/v1/news/{draft_id}")).status_code == 404

    # /version 返回构建信息
    cfg.app_version = "1.2.0"
    cfg.git_commit = "abc1234"
    r_ver = await client.get("/version")
    assert r_ver.status_code == 200
    assert r_ver.json()["version"] == "1.2.0"
    assert r_ver.json()["commit"] == "abc1234"

    # /api/v1/client-logs 清洗字段、截断超长消息、校验大小和合法 JSON
    assert (
        await client.post("/api/v1/client-logs", content=b"not-json")
    ).status_code == 400
    assert (
        await client.post("/api/v1/client-logs", content=b"x" * (64 * 1024 + 1))
    ).status_code == 413

    posted_docs: list[dict[str, Any]] = []

    async def fake_write_es(
        docs: list[dict[str, Any]],
        *,
        settings: Settings,
        prefix: str | None = None,
        request_timeout: float = 3.0,
    ) -> bool:
        posted_docs.extend(docs)
        assert prefix == "portal-frontend"
        return True

    monkeypatch.setattr("portal.modules.web.router.write_es_documents", fake_write_es)
    r_log = await client.post(
        "/api/v1/client-logs",
        json=[
            {
                "type": "error",
                "level": "error",
                "message": "m" * 600,
                "secret_injected": "drop-me",
                "status": 500,
            }
        ],
    )
    assert r_log.status_code == 200 and r_log.json() == {"ok": True}
    assert len(posted_docs) == 1
    assert len(posted_docs[0]["message"]) == 512
    assert "secret_injected" not in posted_docs[0]
    assert posted_docs[0]["status"] == 500
