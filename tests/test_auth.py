"""Step 3 验收测试：管理员防爆破、OIDC PKCE/验签、身份隔离、工号联动失效与单点。"""

from __future__ import annotations

import re
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from joserfc import jwt
from joserfc.jwk import RSAKey
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from portal.auth.service import bind_sso_user
from portal.core.config import Settings, clear_settings_cache
from portal.core.crypto import hash_password
from portal.core.db import get_db
from portal.core.redis import RedisHelper, get_redis
from portal.db.models import AuditLog, User, UserAuthIdentity, UserPlatformCredential
from portal.main import create_app


@pytest.fixture()
async def auth_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db_engine: AsyncEngine,
    fake_redis: RedisHelper,
) -> AsyncIterator[tuple[httpx.AsyncClient, async_sessionmaker[AsyncSession], Settings]]:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("PORTAL_SECRET_KEY", "test-secret-key-at-least-32-chars-long-001")
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("AUTH_MODE", "oidc")
    monkeypatch.setenv("OIDC_ISSUER", "http://bridge.test:8801")
    monkeypatch.setenv("OIDC_CLIENT_ID", "portal-client")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "portal-secret")
    monkeypatch.setenv("OIDC_REDIRECT_URI", "https://portal.test/sso/callback")
    monkeypatch.setenv("NEWAPI_BASE", "https://llm.test")
    monkeypatch.setenv("AISTATION_BASE", "https://aist.test")
    monkeypatch.setenv("AISTATION_SSO_ENTRY", "https://aist.test/api/idam/v1/sso/login")
    monkeypatch.setenv("RESEARCH_BASE", "https://research.test")
    monkeypatch.setenv("DATA_BASE", "https://data.test")
    monkeypatch.setenv("DIFY_BASE", "https://dify.test")
    monkeypatch.setenv("DIFY_SSO_ENTRY", "https://dify.test/sso/oidc")
    monkeypatch.setenv("NEWS_ASSETS_DIR", str(tmp_path / "news-assets"))
    monkeypatch.setenv("FRONTEND_DIST_DIR", str(tmp_path / "frontend-dist"))
    clear_settings_cache()
    cfg = Settings()

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)

    app = create_app(settings=cfg, manage_lifespan=False)

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = _override_db

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="https://portal.test",
        follow_redirects=False,
    ) as client:
        yield client, factory, cfg


async def test_public_login_pages_and_sso_assets(
    auth_client: tuple[httpx.AsyncClient, async_sessionmaker[AsyncSession], Settings],
) -> None:
    client, _, _ = auth_client
    for path in ("/login", "/login.html"):
        r = await client.get(path)
        assert r.status_code == 302 and r.headers["location"] == "/start"

    r_go = await client.get("/go")
    assert r_go.status_code == 302 and r_go.headers["location"] == "/sso/begin"

    r_start = await client.get("/start")
    assert r_start.status_code == 200
    assert "/admin-login" not in r_start.text
    assert "/index_v/index.html" in r_start.text

    r_css = await client.get("/sso-assets/auth.css")
    assert r_css.status_code == 200 and "text/css" in r_css.headers["content-type"]

    r_js = await client.get("/sso-assets/platform-login.js")
    assert r_js.status_code == 200 and "javascript" in r_js.headers["content-type"]

    r_missing = await client.get("/sso-assets/other.js")
    assert r_missing.status_code == 404


async def test_local_admin_login_csrf_and_rate_limit(
    auth_client: tuple[httpx.AsyncClient, async_sessionmaker[AsyncSession], Settings],
) -> None:
    client, factory, _ = auth_client

    async with factory() as s:
        u = User(employee_no=None, name="超级运维", role_code="super_admin", status="active")
        s.add(u)
        await s.flush()
        s.add(
            UserAuthIdentity(
                user_id=u.id,
                auth_type="local_password",
                username="rootadmin",
                password_hash=hash_password("AdminPass#123"),
            )
        )
        await s.commit()

    # 1. 获取表单与 CSRF Cookie
    page = await client.get("/admin-login")
    assert page.status_code == 200
    match = re.search(r'name="_csrf" value="([^"]+)"', page.text)
    assert match is not None
    csrf = match.group(1)

    # 2. CSRF 缺失报错 400（响应会轮换新的 _csrf 与 Cookie）
    bad_csrf = await client.post(
        "/admin-login",
        data={"username": "rootadmin", "password": "wrong", "_csrf": "bad"},
    )
    assert bad_csrf.status_code == 400
    fresh = re.search(r'name="_csrf" value="([^"]+)"', bad_csrf.text)
    assert fresh is not None
    csrf = fresh.group(1)

    # 3. 连续 5 次密码错误触发 429 限流（每次使用页面返回的当前 _csrf）
    for _ in range(5):
        fail_resp = await client.post(
            "/admin-login",
            data={"username": "rootadmin", "password": "wrong-password", "_csrf": csrf},
        )
        assert fail_resp.status_code == 401
        nxt = re.search(r'name="_csrf" value="([^"]+)"', fail_resp.text)
        assert nxt is not None
        csrf = nxt.group(1)
    limited = await client.post(
        "/admin-login",
        data={"username": "rootadmin", "password": "wrong-password", "_csrf": csrf},
    )
    assert limited.status_code == 429
    nxt2 = re.search(r'name="_csrf" value="([^"]+)"', limited.text)
    assert nxt2 is not None
    csrf = nxt2.group(1)

    # 清掉该测试限流键，测正常 Argon2id 登录与会话签发
    await RedisHelper(get_redis()).delete_prefix("portal:rl:admin_fail:")
    ok_resp = await client.post(
        "/admin-login",
        data={"username": "rootadmin", "password": "AdminPass#123", "_csrf": csrf},
    )
    assert ok_resp.status_code == 302
    assert ok_resp.headers["location"] == "/"
    assert "portal_session" in client.cookies

    # 验证审计写入了客户端 IP
    async with factory() as s:
        ident = await s.scalar(
            select(UserAuthIdentity).where(UserAuthIdentity.username == "rootadmin")
        )
        assert ident is not None and ident.password_hash is not None
        assert ident.password_hash.startswith("$argon2")
        audit = await s.scalar(
            select(AuditLog).where(AuditLog.action == "login.success").order_by(AuditLog.id.desc())
        )
        assert audit is not None and audit.ip == "127.0.0.1"

    # 访问 /api/whoami 与 /api/v1/session
    who = await client.get("/api/whoami")
    assert who.status_code == 200
    assert who.json()["roles"] == "super_admin"

    sess_info = await client.get("/api/v1/session")
    assert sess_info.status_code == 200
    assert sess_info.json()["code"] == "OK"
    assert sess_info.json()["data"]["mode"] == "authenticated"

    # authz_revision 递增后原有会话立即 401
    async with factory() as s:
        admin_user = await s.scalar(select(User).where(User.name == "超级运维"))
        assert admin_user is not None
        admin_user.authz_revision += 1
        await s.commit()

    revoked = await client.get("/api/whoami")
    assert revoked.status_code == 401


def _rsa_jwk_and_private_pem() -> tuple[dict[str, Any], bytes]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    key = RSAKey.import_key(private_key.public_key(), {"kid": "bridge-k1", "use": "sig"})
    return {"keys": [key.as_dict()]}, pem


async def test_oidc_pkce_callback_replay_protection_and_identity_isolation(
    auth_client: tuple[httpx.AsyncClient, async_sessionmaker[AsyncSession], Settings],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory, cfg = auth_client
    jwks_doc, priv_pem = _rsa_jwk_and_private_pem()

    # 在库里预先创建一个同工号占位用户 + 一个本地管理员账号
    async with factory() as s:
        s.add(User(employee_no="E100", name="待绑定科研员", role_code="researcher"))
        local_user = User(employee_no="LOCAL1", name="本地管理员", role_code="admin")
        s.add(local_user)
        await s.flush()
        s.add(
            UserAuthIdentity(
                user_id=local_user.id,
                auth_type="local_password",
                username="local1",
                password_hash="x",
            )
        )
        await s.commit()

    captured_nonce: dict[str, str] = {}

    class _MockAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _MockAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, **kwargs: Any) -> httpx.Response:
            req = httpx.Request("GET", url)
            if url.endswith("/.well-known/openid-configuration"):
                return httpx.Response(
                    200,
                    json={
                        "issuer": "http://bridge.test:8801",
                        "authorization_endpoint": "http://bridge.test:8801/authorize",
                        "token_endpoint": "http://bridge.test:8801/token",
                        "jwks_uri": "http://bridge.test:8801/jwks",
                    },
                    request=req,
                )
            if url.endswith("/jwks"):
                return httpx.Response(200, json=jwks_doc, request=req)
            return httpx.Response(404, request=req)

        async def post(self, url: str, data: Any = None, **kwargs: Any) -> httpx.Response:
            req = httpx.Request("POST", url)
            if url.endswith("/token"):
                now = int(time.time())
                token_str = jwt.encode(
                    {"alg": "RS256", "kid": "bridge-k1"},
                    {
                        "iss": "http://bridge.test:8801",
                        "sub": "sso-sub-e100",
                        "aud": "portal-client",
                        "iat": now,
                        "exp": now + 300,
                        "nonce": captured_nonce["val"],
                        "person_code": "E100",
                        "name": "赵老师",
                        "email": "zhao@lab.cn",
                        "department": "信息所",
                    },
                    RSAKey.import_key(priv_pem),
                )
                return httpx.Response(200, json={"id_token": token_str}, request=req)
            return httpx.Response(404, request=req)

    monkeypatch.setattr("portal.auth.oidc.httpx.AsyncClient", _MockAsyncClient)

    begin = await client.get("/sso/begin")
    assert begin.status_code == 302
    loc = urlsplit(begin.headers["location"])
    qs = parse_qs(loc.query)
    state = qs["state"][0]
    captured_nonce["val"] = qs["nonce"][0]
    assert qs["code_challenge_method"] == ["S256"]

    # 正确回调绑定到占位 E100 并自动建部门
    cb = await client.get(f"/sso/callback?code=authcode-1&state={state}")
    assert cb.status_code == 302 and cb.headers["location"] == "/#services/all"
    assert "portal_session" in client.cookies

    # 同一 state 二次重放必须被 GETDEL 拦截
    replay = await client.get(f"/sso/callback?code=authcode-1&state={state}")
    assert replay.status_code == 400

    # 验证同一用户直接换工号登录后清理旧 NewAPI 绑定并递增 authz_revision
    async with factory() as s:
        bound_u = await s.scalar(select(User).where(User.employee_no == "E100"))
        assert bound_u is not None and bound_u.name == "赵老师"
        s.add(
            UserPlatformCredential(
                user_id=bound_u.id,
                platform_code="newapi",
                bound_employee_no="E100",
                bound_origin="https://llm.ai.izaas.cn",
                encrypted_secret="enc-token",
            )
        )
        await s.commit()

        await bind_sso_user(
            s,
            auth_type="oidc",
            claims={
                "issuer": "http://bridge.test:8801",
                "subject": "sso-sub-e100",
                "employee": "E101",
                "name": "赵老师",
                "email": "",
                "department": "信息所",
            },
            settings=cfg,
        )
        await s.commit()

        cred_left = await s.scalar(
            select(UserPlatformCredential).where(UserPlatformCredential.user_id == bound_u.id)
        )
        assert cred_left is None
        refreshed = await s.get(User, bound_u.id)
        assert refreshed is not None and refreshed.authz_revision == 2

        # 试图把 SSO 身份绑到拥有 local_password 的 LOCAL1 工号必须拒绝 (409)
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc_info:
            await bind_sso_user(
                s,
                auth_type="oidc",
                claims={
                    "issuer": "http://bridge.test:8801",
                    "subject": "sso-sub-hijack",
                    "employee": "LOCAL1",
                    "name": "冒充者",
                },
                settings=cfg,
            )
        assert exc_info.value.status_code == 409

    # /logout 清除会话
    out = await client.get("/logout")
    assert out.status_code == 302 and out.headers["location"] == "/"
    assert (await client.get("/api/whoami")).status_code == 401


async def test_platform_sso_launch_and_aliases(
    auth_client: tuple[httpx.AsyncClient, async_sessionmaker[AsyncSession], Settings],
) -> None:
    client, factory, _ = auth_client

    # 未登录调用 prepare 返回 401 JSON
    unauth = await client.get("/sso/newapi/prepare")
    assert unauth.status_code == 401
    assert unauth.json()["code"] == "UNAUTHENTICATED"

    # 创建有效管理员会话并写 Cookie
    async with factory() as s:
        u = User(employee_no="E200", name="测试员", role_code="admin", status="active")
        s.add(u)
        await s.commit()
        from portal.auth.session import create_portal_session

        redis_helper = RedisHelper(get_redis())
        token, _ = await create_portal_session(redis_helper, user=u, settings=Settings())

    client.cookies.set("portal_session", token)

    # 验证 /apps/* 与 /sso/launch 映射
    r_alias = await client.get("/apps/agentlab")
    assert r_alias.status_code == 302 and r_alias.headers["location"] == "/sso/launch?platform=dify"

    r_research = await client.get("/apps/research")
    assert (
        r_research.status_code == 302
        and r_research.headers["location"] == "/sso/launch?platform=research"
    )

    r_aist_home = await client.get("/sso/launch?platform=aistation&mode=home")
    assert r_aist_home.status_code == 302
    assert r_aist_home.headers["location"] == "https://aist.test/index.html"

    r_dify_prepare = await client.get("/sso/dify/prepare")
    assert r_dify_prepare.status_code == 200
    assert r_dify_prepare.json()["data"]["authorization_url"] == "https://dify.test/sso/oidc"


async def test_oidc_claims_registry_and_origin_normalization(
    auth_client: tuple[httpx.AsyncClient, async_sessionmaker[AsyncSession], Settings],
) -> None:
    """验证 OIDC 改用 JWTClaimsRegistry 校验与 SSO 入口改用 normalize_origin。"""
    from portal.auth.oidc import AsyncOIDCClient, OIDCError
    from portal.auth.sso_platforms import _validate_start_entry

    _, _, cfg = auth_client
    jwks_doc, priv_pem = _rsa_jwk_and_private_pem()

    def _handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if url_str.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": "http://bridge.test:8801",
                    "authorization_endpoint": "http://bridge.test:8801/authorize?tenant=ai4s",
                    "token_endpoint": "http://bridge.test:8801/token",
                    "jwks_uri": "http://bridge.test:8801/jwks",
                },
            )
        if url_str.endswith("/jwks"):
            return httpx.Response(200, json=jwks_doc)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as mock_http:
        oidc = AsyncOIDCClient(cfg, RedisHelper(get_redis()), http_client=mock_http)
        auth_url = await oidc.authorize_url(
            state="st-1",
            nonce="nc-1",
            challenge="ch-1",
            redirect_uri="https://portal.test/sso/callback",
        )
        assert auth_url.count("?") == 1
        assert "tenant=ai4s" in auth_url and "state=st-1" in auth_url
        now = int(time.time())
        key = RSAKey.import_key(priv_pem)
        ok_token = jwt.encode(
            {"alg": "RS256", "kid": "bridge-k1"},
            {
                "iss": "http://bridge.test:8801/",
                "sub": "sub-1",
                "aud": ["portal-client", "other-client"],
                "azp": "portal-client",
                "iat": now,
                "exp": now + 300,
                "nonce": "nc-1",
                "person_code": "E300",
            },
            key,
        )
        claims = await oidc.verify_id_token(id_token=ok_token, nonce="nc-1")
        assert claims["issuer"] == "http://bridge.test:8801"
        assert claims["employee"] == "E300"

        for bad_payload in (
            {
                "iss": "http://bridge.test:8801",
                "sub": "sub-1",
                "aud": "portal-client",
                "iat": now,
                "exp": now + 300,
                "nonce": "wrong-nonce",
            },
            {
                "iss": "http://bridge.test:8801",
                "sub": "sub-1",
                "aud": "other-client",
                "iat": now,
                "exp": now + 300,
                "nonce": "nc-1",
            },
            {
                "iss": "http://bridge.test:8801",
                "sub": "sub-1",
                "aud": ["portal-client", "other-client"],
                "iat": now,
                "exp": now + 300,
                "nonce": "nc-1",
            },
        ):
            bad_tok = jwt.encode({"alg": "RS256", "kid": "bridge-k1"}, bad_payload, key)
            with pytest.raises(OIDCError):
                await oidc.verify_id_token(id_token=bad_tok, nonce="nc-1")

    assert (
        _validate_start_entry(
            "https://aist.test",
            "https://aist.test:443/api/idam/v1/sso/login",
            "算力平台",
        )
        == "https://aist.test:443/api/idam/v1/sso/login"
    )

