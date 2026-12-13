"""认证、本地管理员登录、会话上下文、SSO 绑定隔离与平台入口测试。"""

from __future__ import annotations

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.config import Settings
from portal.core.redis import RedisHelper
from portal.models import User
from portal.services.auth.service import bind_sso_user
from tests.conftest import issue_auth_headers, make_user


async def test_local_admin_login_session_and_logout(
    client: httpx.AsyncClient,
) -> None:
    page = await client.get("/admin-login")
    assert page.status_code == 200
    csrf = page.cookies.get("portal_admin_csrf")
    assert csrf

    bad = await client.post(
        "/admin-login",
        data={"username": "rootadmin", "password": "wrong", "_csrf": csrf},
    )
    assert bad.status_code == 401

    page2 = await client.get("/admin-login")
    csrf2 = page2.cookies.get("portal_admin_csrf") or ""
    ok = await client.post(
        "/admin-login",
        data={"username": "rootadmin", "password": "StrongPassword!123", "_csrf": csrf2},
        follow_redirects=False,
    )
    assert ok.status_code == 302
    assert ok.cookies.get("portal_session")

    who = await client.get("/api/whoami")
    assert who.status_code == 200
    assert who.json()["roles"] == "super_admin"

    sess = await client.get("/api/v1/session")
    assert sess.status_code == 200
    body = sess.json()
    assert body["code"] == "OK"
    assert body["data"]["mode"] == "authenticated"
    assert body["data"]["role_code"] == "super_admin"

    out = await client.get("/logout", follow_redirects=False)
    assert out.status_code == 302
    who_after = await client.get("/api/whoami")
    assert who_after.status_code == 401


async def test_sso_bind_user_isolation_and_platform_prepare(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    fake_redis: RedisHelper,
    test_settings: Settings,
) -> None:
    user = await bind_sso_user(
        db_session,
        auth_type="oidc",
        claims={
            "issuer": "https://bridge.example.com",
            "subject": "sub-1001",
            "employee": "E1001",
            "name": "张研究员",
            "email": "e1001@example.com",
            "department": "信息中心",
            "job_title_code": "T10",
        },
        settings=test_settings,
    )
    await db_session.commit()
    assert user.employee_no == "E1001"
    loaded = await db_session.scalar(select(User).where(User.employee_no == "E1001"))
    assert loaded is not None

    unauth_prep = await client.get("/sso/datahub/prepare")
    assert unauth_prep.status_code == 401
    assert unauth_prep.json()["code"] == "UNAUTHENTICATED"

    read_headers, _ = await issue_auth_headers(fake_redis, user, test_settings)
    prep = await client.get("/sso/datahub/prepare", headers=read_headers)
    assert prep.status_code == 200
    assert prep.json()["data"]["authorization_url"] == "https://datahub.example.com/"

    launch = await client.get(
        "/sso/launch?platform=datahub",
        headers=read_headers,
        follow_redirects=False,
    )
    assert launch.status_code == 302
    assert launch.headers["location"] == "https://datahub.example.com/"


async def test_whoami_returns_401_when_unauthenticated(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    fake_redis: RedisHelper,
    test_settings: Settings,
) -> None:
    assert (await client.get("/api/whoami")).status_code == 401
    researcher = await make_user(db_session, employee_no="E2002", name="李工")
    read_headers, _ = await issue_auth_headers(fake_redis, researcher, test_settings)
    resp = await client.get("/api/whoami", headers=read_headers)
    assert resp.status_code == 200
    assert resp.json()["person_code"] == "E2002"
