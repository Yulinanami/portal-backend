"""SQLAlchemy 2.0 Base、跨 MySQL 8 / SQLite 测试方言类型映射与通用 Mixin。"""

from __future__ import annotations

from datetime import datetime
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
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from portal.core.db import utcnow_naive

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uk_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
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


def ci_varchar(length: int) -> String:
    return String(length).with_variant(
        mysql.VARCHAR(length, collation="utf8mb4_0900_ai_ci"),
        "mysql",
    )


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
