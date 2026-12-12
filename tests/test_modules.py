"""门户领域模块端到端测试：配置、人员、中心概况、新闻与图片资产、文档库、个人中心与 Web。"""

from __future__ import annotations

import base64

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.config import Settings
from portal.core.redis import RedisHelper
from portal.database import utcnow_naive
from portal.models import Notification, User
from tests.conftest import issue_auth_headers, make_user

# 1x1 有效 PNG 像素
_TINY_PNG_B64 = base64.b64encode(
    bytes.fromhex(
        "89504E470D0A1A0A0000000D49484452000000010000000108060000001F15C489"
        "0000000D49444154789C6360000000020001E221BC330000000049454E44AE426082"
    )
).decode("ascii")


async def _super_admin_auth(
    db_session: AsyncSession,
    fake_redis: RedisHelper,
    test_settings: Settings,
) -> tuple[User, dict[str, str], dict[str, str]]:
    admin = await db_session.scalar(select(User).where(User.role_code == "super_admin"))
    assert admin is not None
    cookies, headers = await issue_auth_headers(fake_redis, admin, test_settings)
    return admin, cookies, headers


async def test_config_and_settings_etag_and_origin_guard(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    fake_redis: RedisHelper,
    test_settings: Settings,
) -> None:
    _, cookies, headers = await _super_admin_auth(db_session, fake_redis, test_settings)

    plats = await client.get("/api/v1/platforms", cookies=cookies)
    assert plats.status_code == 200
    assert len(plats.json()["data"]["items"]) >= 1

    cfg_resp = await client.get("/api/v1/admin/settings", cookies=cookies)
    assert cfg_resp.status_code == 200
    etag = cfg_resp.headers["etag"]

    bad_origin = await client.put(
        "/api/v1/admin/settings",
        cookies=cookies,
        headers={**headers, "If-Match": etag},
        json={
            "endpoints": {
                "model": "https://evil.invalid",
                "agent": "https://dify.example.com",
                "compute": "https://aistation.example.com",
                "bridge": "https://bridge.example.com",
            },
            "urls": {
                "assistant": "https://research.example.com",
                "data": "https://datahub.example.com",
            },
        },
    )
    assert bad_origin.status_code == 422

    ok_put = await client.put(
        "/api/v1/admin/settings",
        cookies=cookies,
        headers={**headers, "If-Match": etag},
        json={
            "endpoints": {
                "model": "https://newapi.example.com",
                "agent": "https://dify.example.com",
                "compute": "https://aistation.example.com",
                "bridge": "https://bridge.example.com",
            },
            "urls": {
                "assistant": "https://research.example.com",
                "data": "https://datahub.example.com",
            },
        },
    )
    assert ok_put.status_code == 200
    assert ok_put.json()["data"]["row_version"] == 2


async def test_people_crud_roles_and_about(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    fake_redis: RedisHelper,
    test_settings: Settings,
) -> None:
    _, cookies, headers = await _super_admin_auth(db_session, fake_redis, test_settings)

    created = await client.post(
        "/api/v1/admin/people",
        cookies=cookies,
        headers=headers,
        json={
            "code": "U9001",
            "name": "王博士",
            "email": "u9001@example.com",
            "department": "智能育种所",
            "group": "AI育种组",
            "role": "科研人员",
            "status": "启用",
        },
    )
    assert created.status_code == 200
    uid = created.json()["data"]["id"]
    etag = created.headers["etag"]

    listing = await client.get(
        "/api/v1/admin/people?q=U9001&department=智能育种所",
        cookies=cookies,
    )
    assert listing.status_code == 200
    assert listing.json()["data"]["total"] == 1

    updated = await client.patch(
        f"/api/v1/admin/people/{uid}",
        cookies=cookies,
        headers={**headers, "If-Match": etag},
        json={
            "code": "U9001",
            "name": "王研究员",
            "email": "u9001@example.com",
            "department": "智能育种所",
            "group": "AI育种组",
            "role": "系统管理员",
            "status": "启用",
        },
    )
    assert updated.status_code == 200
    assert updated.json()["data"]["role_code"] == "admin"

    roles = await client.get("/api/v1/admin/roles", cookies=cookies)
    assert roles.status_code == 200
    assert any(
        item["code"] == "admin" and item["count"] >= 1
        for item in roles.json()["data"]["items"]
    )

    about_get = await client.get("/api/v1/about")
    assert about_get.status_code == 200
    about_etag = about_get.headers["etag"]
    about_put = await client.put(
        "/api/v1/admin/about",
        cookies=cookies,
        headers={**headers, "If-Match": about_etag},
        json={"intro_markdown": "# 新简介", "org_markdown": "## 新架构"},
    )
    assert about_put.status_code == 200
    assert about_put.json()["data"]["intro_markdown"] == "# 新简介"


async def test_news_lifecycle_assets_and_documents(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    fake_redis: RedisHelper,
    test_settings: Settings,
) -> None:
    _, cookies, headers = await _super_admin_auth(db_session, fake_redis, test_settings)

    up = await client.post(
        "/api/v1/admin/news/assets",
        cookies=cookies,
        headers=headers,
        json={"mime": "image/png", "data_base64": f"data:image/png;base64,{_TINY_PNG_B64}"},
    )
    assert up.status_code == 200
    asset_id = up.json()["data"]["id"]

    cat_resp = await client.post(
        "/api/v1/admin/news/categories",
        cookies=cookies,
        headers=headers,
        json={"code": "ai-brief", "name": "科研简报", "sort_order": 5, "is_visible": True},
    )
    assert cat_resp.status_code == 200

    art_resp = await client.post(
        "/api/v1/admin/news",
        cookies=cookies,
        headers=headers,
        json={
            "title": "农业大模型平台上线",
            "category_code": "ai-brief",
            "body_markdown": f"![cover](/api/v1/news/assets/{asset_id})\n正文测试内容。",
            "cover_asset_id": asset_id,
            "pinned": True,
            "status": "published",
        },
    )
    assert art_resp.status_code == 200
    news_id = art_resp.json()["data"]["id"]
    news_etag = art_resp.headers["etag"]

    pub_list = await client.get("/api/v1/news?category=ai-brief&page=1&page_size=5")
    assert pub_list.status_code == 200
    assert pub_list.json()["data"]["total"] == 1

    pub_detail = await client.get(f"/api/v1/news/{news_id}")
    assert pub_detail.status_code == 200
    assert pub_detail.json()["data"]["title"] == "农业大模型平台上线"

    asset_img = await client.get(f"/api/v1/news/assets/{asset_id}")
    assert asset_img.status_code == 200
    assert asset_img.headers["content-type"] == "image/png"

    status_resp = await client.patch(
        f"/api/v1/admin/news/{news_id}/status",
        cookies=cookies,
        headers={**headers, "If-Match": news_etag},
        json={"status": "offline"},
    )
    assert status_resp.status_code == 200
    archived = await client.get(f"/api/v1/news/{news_id}")
    assert archived.status_code == 200
    assert archived.json()["data"]["reason"] == "archived"

    doc_post = await client.post(
        "/api/v1/admin/documents",
        cookies=cookies,
        headers=headers,
        json={
            "id": "guide-start",
            "module": "global",
            "title": "快速开始",
            "kind": "操作指南",
            "markdown": "## 步骤\n1. 登录门户。",
            "refs": "内部手册",
        },
    )
    assert doc_post.status_code == 200
    doc_etag = doc_post.headers["etag"]

    docs_list = await client.get("/api/v1/documents?q=快速&module=global", cookies=cookies)
    assert docs_list.status_code == 200
    assert docs_list.json()["data"]["total"] == 1

    doc_put = await client.put(
        "/api/v1/admin/documents/guide-start",
        cookies=cookies,
        headers={**headers, "If-Match": doc_etag},
        json={
            "id": "guide-start",
            "module": "global",
            "title": "快速开始",
            "kind": "操作指南",
            "markdown": "## 步骤\n1. 登录并打开工作台。",
            "refs": "v2",
        },
    )
    assert doc_put.status_code == 200

    exported = await client.get("/api/v1/admin/documents/export", cookies=cookies)
    assert exported.status_code == 200
    assert "attachment" in exported.headers["content-disposition"]
    assert exported.json()["schema_version"] == 1


async def test_personal_messages_logs_and_web_endpoints(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    fake_redis: RedisHelper,
    test_settings: Settings,
) -> None:
    test_settings.research_token = ""
    test_settings.datahub_token = ""
    user = await make_user(db_session, employee_no="E3001", name="赵研究员")
    db_session.add(
        Notification(
            source_system="research",
            source_event_id="evt-1",
            recipient_user_id=user.id,
            kind="任务通知",
            title="文献编译完成",
            description="已完成 3 篇文献索引",
            occurred_at=utcnow_naive(),
        )
    )
    await db_session.commit()

    cookies, headers = await issue_auth_headers(fake_redis, user, test_settings)

    msgs = await client.get("/api/v1/messages", cookies=cookies)
    assert msgs.status_code == 200
    assert msgs.json()["data"]["unread"] == 1

    read_resp = await client.post("/api/v1/messages/read-all", cookies=cookies, headers=headers)
    assert read_resp.status_code == 200
    assert read_resp.json()["data"]["items"][0]["read"] is True

    logs = await client.get("/api/v1/operation-logs", cookies=cookies)
    assert logs.status_code == 200
    assert logs.json()["data"]["total"] >= 1

    boot = await client.get("/api/v1/frontend-bootstrap", cookies=cookies)
    assert boot.status_code == 200
    assert boot.json()["data"]["identity"]["person_code"] == "E3001"

    assert (await client.get("/version")).status_code == 200
    health = await client.get("/healthz")
    assert health.status_code == 200
    assert health.json()["ok"] is True

    ack = await client.post(
        "/api/v1/client-logs",
        json=[{"type": "perf", "metric": "LCP", "value": 1200}],
    )
    assert ack.status_code == 200
    assert ack.json() == {"ok": True}
