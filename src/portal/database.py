"""异步 SQLAlchemy 引擎、会话工厂、ORM 基类与通用列类型。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta, timezone
from typing import Annotated

from sqlalchemy import (
    BigInteger,
    DateTime,
    Integer,
    LargeBinary,
    MetaData,
    SmallInteger,
    String,
    Text,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from portal.core.config import Settings, get_settings

CST = timezone(timedelta(hours=8))

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uk_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

MYSQL_TABLE_KWARGS: dict[str, str] = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_0900_ai_ci",
}

UBigInt = BigInteger().with_variant(mysql.BIGINT(unsigned=True), "mysql")
UInt = Integer().with_variant(mysql.INTEGER(unsigned=True), "mysql")
UTinyInt = SmallInteger().with_variant(mysql.TINYINT(unsigned=True), "mysql")
UTCDateTime = DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql")
MediumText = Text().with_variant(mysql.MEDIUMTEXT(), "mysql")
Binary32 = LargeBinary(32).with_variant(mysql.BINARY(32), "mysql")

BigIntPK = Annotated[
    int,
    mapped_column(
        BigInteger()
        .with_variant(Integer, "sqlite")
        .with_variant(mysql.BIGINT(unsigned=True), "mysql"),
        primary_key=True,
        autoincrement=True,
    ),
]


def bin_varchar(length: int) -> String:
    """精确区分大小写的字符串列（MySQL 8 使用 utf8mb4_0900_bin）。"""
    return String(length).with_variant(
        mysql.VARCHAR(length, collation="utf8mb4_0900_bin"),
        "mysql",
    )


def utcnow_naive() -> datetime:
    """返回无时区标志的 UTC 时间（匹配 MySQL DATETIME(6) 规范）。"""
    return datetime.now(UTC).replace(tzinfo=None)


def cst_today_str() -> str:
    """返回东八区当前日期 YYYY-MM-DD。"""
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


class Base(DeclarativeBase):
    """全局 ORM 基类。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    """UTC 创建与更新时间 Mixin。"""

    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=utcnow_naive,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=utcnow_naive,
        onupdate=utcnow_naive,
    )


class RowVersionMixin:
    """乐观锁版本号 Mixin。"""

    row_version: Mapped[int] = mapped_column(
        UBigInt,
        nullable=False,
        default=1,
    )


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
    """在发起外部平台 HTTP 请求前结束只读事务并立即归还数据库连接池槽位。"""
    if not session.in_transaction():
        return
    if session.new or session.dirty or session.deleted:
        return
    await session.close()
