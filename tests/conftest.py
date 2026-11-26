"""共享 pytest 夹具：独立环境变量、内存 SQLite 与 FakeRedis。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import fakeredis.aioredis
import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from portal.auth.session import SESSION_COOKIE, create_portal_session
from portal.cli import run_bootstrap
from portal.core.config import Settings, clear_settings_cache
from portal.core.db import build_async_engine, get_db
from portal.core.redis import RedisHelper, close_redis, init_redis
from portal.db.base import Base
from portal.db.models import User
from portal.main import create_app


@pytest.fixture()
def test_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("PORTAL_SECRET_KEY", "test-secret-key-at-least-32-chars-long-001")
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("NEWS_ASSETS_DIR", str(tmp_path / "news-assets"))
    dist_dir = tmp_path / "frontend-dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    (dist_dir / "v2.html").write_text(
        "<!doctype html><html><head><title>Portal</title></head>"
        "<body><div id='app'></div></body></html>",
        encoding="utf-8",
    )
    (dist_dir / ".vite").mkdir(exist_ok=True)
    (dist_dir / ".vite" / "manifest.json").write_text("{}", encoding="utf-8")
    (dist_dir / "assets").mkdir(exist_ok=True)
    (dist_dir / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    monkeypatch.setenv("FRONTEND_DIST_DIR", str(dist_dir))
    clear_settings_cache()
    return Settings()


@pytest.fixture()
async def db_engine(test_settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = build_async_engine(test_settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture()
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session


@pytest.fixture()
async def fake_redis() -> AsyncIterator[RedisHelper]:
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    init_redis(client=client)
    try:
        yield RedisHelper(client)
    finally:
        await close_redis()


PortalClientTuple = tuple[
    httpx.AsyncClient,
    async_sessionmaker[AsyncSession],
    Settings,
    RedisHelper,
]


@pytest.fixture()
async def portal_client(
    test_settings: Settings,
    db_engine: AsyncEngine,
    fake_redis: RedisHelper,
) -> AsyncIterator[PortalClientTuple]:
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as s:
        await run_bootstrap(s, test_settings)

    app = create_app(settings=test_settings, manage_lifespan=False)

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
        yield client, factory, test_settings, fake_redis


async def login_as(
    client: httpx.AsyncClient,
    redis_helper: RedisHelper,
    settings: Settings,
    user: User,
) -> dict[str, str]:
    """测试辅助：签发会话并设置 Cookie 与写请求头。"""
    token, sess = await create_portal_session(redis_helper, user=user, settings=settings)
    client.cookies.set(SESSION_COOKIE, token)
    return {
        "X-CSRF-Token": str(sess["csrf_token"]),
        "Origin": "https://portal.test",
    }
