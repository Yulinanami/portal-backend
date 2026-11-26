"""共享 pytest 夹具：独立环境变量、内存 SQLite 与 FakeRedis。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import fakeredis.aioredis
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from portal.core.config import Settings, clear_settings_cache
from portal.core.db import build_async_engine
from portal.core.redis import RedisHelper, close_redis, init_redis
from portal.db.base import Base


@pytest.fixture()
def test_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("PORTAL_SECRET_KEY", "test-secret-key-at-least-32-chars-long-001")
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("NEWS_ASSETS_DIR", str(tmp_path / "news-assets"))
    monkeypatch.setenv("FRONTEND_DIST_DIR", str(tmp_path / "frontend-dist"))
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
