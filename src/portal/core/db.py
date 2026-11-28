"""异步 SQLAlchemy 引擎、会话工厂与时间工具。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from portal.core.config import Settings, get_settings

CST = timezone(timedelta(hours=8))

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def utcnow_naive() -> datetime:
    """返回无时区标志的 UTC 时间（匹配 MySQL DATETIME(6) 规范）。"""
    return datetime.now(UTC).replace(tzinfo=None)


def cst_today_str() -> str:
    """返回东八区当前日期 YYYY-MM-DD（供科研/数据未接通兜底使用）。"""
    return datetime.now(CST).strftime("%Y-%m-%d")


def format_cst_date(
    value: datetime | None,
    *,
    with_time: bool = False,
    empty: str = "—",
) -> str:
    """将数据库 UTC 时间转为东八区展示字符串，空值返回 `empty`。"""
    if value is None:
        return empty
    aware_utc = value.replace(tzinfo=UTC) if value.tzinfo is None else value
    cst_dt = aware_utc.astimezone(CST)
    return cst_dt.strftime("%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d")


def build_async_engine(settings: Settings) -> AsyncEngine:
    url = settings.async_database_url
    kwargs: dict[str, object] = {
        "echo": False,
        "pool_pre_ping": True,
    }
    if not url.startswith("sqlite"):
        kwargs["pool_recycle"] = 1800
        kwargs["pool_size"] = 15
        kwargs["max_overflow"] = 20
    return create_async_engine(url, **kwargs)


def init_db_engine(settings: Settings | None = None) -> AsyncEngine:
    global _engine, _session_factory
    cfg = settings or get_settings()
    _engine = build_async_engine(cfg)
    _session_factory = async_sessionmaker(
        bind=_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    if _session_factory is None:
        init_db_engine()
    assert _session_factory is not None
    return _session_factory


async def dispose_db_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI AsyncSession 依赖；异常时自动回滚。"""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


async def release_readonly_session(session: AsyncSession) -> None:
    """在发起外部平台 HTTP 请求前结束只读事务并立即归还数据库连接池槽位。

    仅在存在活动事务且无未提交写变更时调用 `close()`：SQLAlchemy 2.0 中 `close()`
    会执行 `expunge_all()` 并回滚只读事务、归还物理连接，保留已加载属性，后续若确需
    写审计或业务落库会自动开启新的短事务。
    """
    if not session.in_transaction():
        return
    if session.new or session.dirty or session.deleted:
        return
    await session.close()
