"""共享 Pytest 测试夹具：SQLite 内存数据库、FakeRedis、引导用户与异步 HTTP 客户端。"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import fakeredis.aioredis
import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from portal.cli import run_bootstrap
from portal.core.config import Settings, get_settings
from portal.core.redis import RedisHelper, close_redis, init_redis
from portal.database import Base, get_db
from portal.main import create_app
from portal.models import Department, User
from portal.services.auth.session import SESSION_COOKIE, create_portal_session, get_redis_helper


@pytest.fixture(autouse=True)
def _test_env() -> Iterator[None]:
    old = os.environ.get("APP_ENV")
    os.environ["APP_ENV"] = "test"
    get_settings.cache_clear()
    yield
    if old is None:
        os.environ.pop("APP_ENV", None)
    else:
        os.environ["APP_ENV"] = old
    get_settings.cache_clear()


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    (dist_dir / "v2.html").write_text(
        "<!doctype html><html><head><title>Portal</title></head><body>app</body></html>",
        encoding="utf-8",
    )
    (dist_dir / "bundle.js").write_text("console.log('ok');", encoding="utf-8")

    assets_dir = tmp_path / "news-assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    return Settings(
        app_env="test",
        portal_secret_key="test-secret-key-at-least-32-bytes-long-1234",
        cookie_secure=False,
        allowed_credential_origins=(
            "https://newapi.example.com,"
            "https://aistation.example.com,"
            "https://dify.example.com,"
            "https://research.example.com,"
            "https://datahub.example.com,"
            "https://bridge.example.com"
        ),
        portal_admin_username="rootadmin",
        portal_admin_password="StrongPassword!123",
        frontend_dist_dir=dist_dir,
        news_assets_dir=assets_dir,
        newapi_base="https://newapi.example.com",
        newapi_admin_token="na-admin-tok",
        newapi_admin_user_id="1",
        dify_base="https://dify.example.com",
        dify_console_email="svc@example.com",
        dify_console_password="dify-svc-password",
        aistation_base="https://aistation.example.com",
        aistation_api_base="https://aistation.example.com/api",
        aistation_svc_user="svc-user",
        aistation_svc_password="svc-password",
        oidc_issuer="https://bridge.example.com",
        oidc_client_id="portal-client",
        oidc_client_secret="portal-secret",
        research_base="https://research.example.com",
        research_token="res-tok",
        datahub_base="https://datahub.example.com",
        datahub_token="dh-tok",
        auth_mode="oidc",
    )


@pytest.fixture
async def db_session(test_settings: Settings) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as session:
        await run_bootstrap(session, test_settings)
        yield session

    await engine.dispose()


@pytest.fixture
async def fake_redis() -> AsyncIterator[RedisHelper]:
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    init_redis(client=client)
    yield RedisHelper(client)
    await close_redis()


@pytest.fixture
async def app(
    test_settings: Settings,
    db_session: AsyncSession,
    fake_redis: RedisHelper,
) -> Any:
    application = create_app(test_settings, manage_lifespan=False)

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    async def _override_redis() -> RedisHelper:
        return fake_redis

    application.dependency_overrides[get_db] = _override_db
    application.dependency_overrides[get_redis_helper] = _override_redis
    return application


@pytest.fixture
async def client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as ac:
        yield ac


async def make_user(
    session: AsyncSession,
    *,
    employee_no: str,
    name: str = "测试用户",
    role_code: str = "researcher",
    department_name: str = "农科研究院",
    job_title_code: str | None = None,
) -> User:
    """在测试库中创建人员并可选关联部门。"""
    dept_id: int | None = None
    if department_name:
        dept = Department(code=f"dept-{employee_no}", name=department_name, status="active")
        session.add(dept)
        await session.flush()
        dept_id = dept.id

    user = User(
        employee_no=employee_no,
        name=name,
        email=f"{employee_no}@example.com",
        department_id=dept_id,
        job_title_code=job_title_code,
        role_code=role_code,
        status="active",
        authz_revision=1,
        row_version=1,
    )
    session.add(user)
    await session.commit()
    return user


async def issue_auth_headers(
    redis_helper: RedisHelper,
    user: User,
    settings: Settings,
) -> tuple[dict[str, str], dict[str, str]]:
    """签发真实 Redis 会话并返回 `(read_headers, write_headers)`。"""
    raw_token, sess_payload = await create_portal_session(
        redis_helper,
        user=user,
        settings=settings,
    )
    read_headers = {"Cookie": f"{SESSION_COOKIE}={raw_token}"}
    write_headers = {
        **read_headers,
        "Origin": "http://testserver",
        "X-CSRF-Token": str(sess_payload["csrf_token"]),
    }
    return read_headers, write_headers
