"""Step 4 验收测试：个人消息全部已读、操作日志 super_admin 口径、前端宿主与 dotfile 404。"""

from __future__ import annotations

from portal.core.db import utcnow_naive
from portal.db.models import AuditLog, Notification, User
from tests.conftest import PortalClientTuple, login_as


async def test_personal_messages_and_operation_logs_scope(
    portal_client: PortalClientTuple,
) -> None:
    client, factory, cfg, redis_helper = portal_client

    async with factory() as s:
        sadmin = User(employee_no="SA1", name="超管", role_code="super_admin", status="active")
        admin = User(employee_no="AD1", name="普通管理", role_code="admin", status="active")
        s.add_all([sadmin, admin])
        await s.flush()
        now = utcnow_naive()
        s.add_all(
            [
                Notification(
                    source_system="portal",
                    source_event_id="ev-1",
                    recipient_user_id=admin.id,
                    kind="系统公告",
                    title="通知一",
                    description="内容一",
                    occurred_at=now,
                ),
                Notification(
                    source_system="portal",
                    source_event_id="ev-2",
                    recipient_user_id=admin.id,
                    kind="任务通知",
                    title="通知二",
                    description="内容二",
                    occurred_at=now,
                ),
                Notification(
                    source_system="portal",
                    source_event_id="ev-other",
                    recipient_user_id=sadmin.id,
                    kind="系统公告",
                    title="别人通知",
                    description="不该被改",
                    occurred_at=now,
                ),
                AuditLog(
                    actor_user_id=sadmin.id,
                    actor_name=sadmin.name,
                    action="settings.update",
                    object_type="settings",
                    object_id="1",
                    result="success",
                    request_id="req-sa",
                    ip="10.0.0.1",
                    detail={"k": 1},
                ),
                AuditLog(
                    actor_user_id=admin.id,
                    actor_name=admin.name,
                    action="news.create",
                    object_type="news",
                    object_id="2",
                    result="success",
                    request_id="req-ad",
                    ip="10.0.0.2",
                    detail={"k": 2},
                ),
            ]
        )
        await s.commit()

    # 个人中心操作日志：普通 admin 与 super_admin 默认都只看本人操作记录
    ad_headers = await login_as(client, redis_helper, cfg, admin)
    logs_ad = await client.get("/api/v1/operation-logs", headers=ad_headers)
    assert logs_ad.status_code == 200
    assert logs_ad.json()["data"]["total"] == 1
    assert logs_ad.json()["data"]["items"][0]["action"] == "news.create"

    # 管理员菜单审计日志：显式带 scope=audit 时 admin 与 super_admin 均可看全站审计日志
    audit_ad = await client.get("/api/v1/operation-logs?scope=audit", headers=ad_headers)
    assert audit_ad.status_code == 200
    assert audit_ad.json()["data"]["total"] >= 2

    read_all = await client.post("/api/v1/messages/read-all", headers=ad_headers, json={})
    assert read_all.status_code == 200
    assert all(m["read"] is True for m in read_all.json()["data"]["items"])

    # super_admin 不带 scope=audit 只看本人；带 scope=audit 看全站，且自己通知未被影响
    sa_headers = await login_as(client, redis_helper, cfg, sadmin)
    logs_sa_self = await client.get("/api/v1/operation-logs", headers=sa_headers)
    assert logs_sa_self.status_code == 200
    assert logs_sa_self.json()["data"]["total"] == 1

    logs_sa_audit = await client.get("/api/v1/operation-logs?scope=audit", headers=sa_headers)
    assert logs_sa_audit.status_code == 200
    assert logs_sa_audit.json()["data"]["total"] >= 3

    sa_msgs = await client.get("/api/v1/messages", headers=sa_headers)
    assert sa_msgs.status_code == 200
    assert sa_msgs.json()["data"]["unread"] == 1


async def test_web_host_bootstrap_dotfiles_and_healthz(
    portal_client: PortalClientTuple,
) -> None:
    client, factory, cfg, redis_helper = portal_client

    # 未登录 bootstrap 返回 401，点文件 .vite 返回 404，健康检查 200
    assert (await client.get("/api/v1/frontend-bootstrap")).status_code == 401
    assert (await client.get("/frontend-assets/.vite/manifest.json")).status_code == 404
    assert (await client.get("/frontend-assets/assets/app.js")).status_code == 200
    assert (await client.get("/news/999999")).status_code == 404
    assert (await client.get("/healthz")).status_code == 200

    async with factory() as s:
        u = User(employee_no="W01", name="门户用户", role_code="researcher", status="active")
        s.add(u)
        await s.commit()
    headers = await login_as(client, redis_helper, cfg, u)

    boot = await client.get("/api/v1/frontend-bootstrap", headers=headers)
    assert boot.status_code == 200
    bdata = boot.json()["data"]
    assert bdata["identity"]["id"] == bdata["data"]["person"]["id"]
    for empty_key in ("people", "models", "compute_jobs", "datasets", "messages", "bills"):
        assert bdata["data"][empty_key] == []
    assert len(bdata["data"]["platforms"]) == 4

    home = await client.get("/")
    assert home.status_code == 200
    assert "window.PORTAL_AUTH_USER=" in home.text
    assert "DEMO-001" not in home.text


async def test_personal_read_all_validation_and_logs_icontains(
    portal_client: PortalClientTuple,
) -> None:
    """验证 ReadAllIn ID 格式校验、操作日志 parse_page_args 上限与 icontains 转义。"""
    client, factory, cfg, redis_helper = portal_client
    async with factory() as s:
        admin = User(employee_no="AD2", name="日志核查员", role_code="admin", status="active")
        s.add(admin)
        await s.flush()
        s.add(
            AuditLog(
                actor_user_id=admin.id,
                actor_name=admin.name,
                action="news.create",
                object_type="news",
                object_id="10",
                result="success",
                request_id="req-log-1",
                ip="10.0.0.3",
                detail={"k": 1},
            )
        )
        await s.commit()

    headers = await login_as(client, redis_helper, cfg, admin)
    bad_ids = await client.post(
        "/api/v1/messages/read-all",
        headers=headers,
        json={"notification_ids": ["abc"]},
    )
    assert bad_ids.status_code == 422

    too_large = await client.get(
        "/api/v1/operation-logs", params={"page_size": 201}, headers=headers
    )
    assert too_large.status_code == 400

    pct = await client.get("/api/v1/operation-logs", params={"q": "%"}, headers=headers)
    assert pct.status_code == 200
    assert pct.json()["data"]["total"] == 0

    hit = await client.get("/api/v1/operation-logs", params={"q": "news.create"}, headers=headers)
    assert hit.status_code == 200
    assert hit.json()["data"]["total"] == 1

    bad_days = await client.get("/api/v1/personal/overview", params={"days": 15}, headers=headers)
    assert bad_days.status_code == 400
    assert "7 天或 30 天" in bad_days.json()["message"]

