"""平台目录、子功能、系统参数与外部应用链路映射 ORM 模型。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from portal.database import (
    MYSQL_TABLE_KWARGS,
    Base,
    BigIntPK,
    RowVersionMixin,
    TimestampMixin,
    UBigInt,
    UTCDateTime,
    UTinyInt,
    bin_varchar,
    utcnow_naive,
)


class Platform(RowVersionMixin, TimestampMixin, Base):
    """⑥ 接入平台目录与动态配置表。"""

    __tablename__ = "platforms"
    __table_args__ = (MYSQL_TABLE_KWARGS,)

    id: Mapped[BigIntPK]
    code: Mapped[str] = mapped_column(bin_varchar(32), nullable=False, unique=True)
    slug: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    short_name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    color: Mapped[str] = mapped_column(String(24), nullable=False, default="blue")
    summary: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    ref_label: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="connected")
    enabled: Mapped[int] = mapped_column(UTinyInt, nullable=False, default=1)
    base_url: Mapped[str] = mapped_column(String(2048), nullable=False, default="")
    entry_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    auth_label: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    updated_by: Mapped[int | None] = mapped_column(
        UBigInt,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    features: Mapped[list[PlatformFeature]] = relationship(
        back_populates="platform",
        cascade="all, delete-orphan",
        order_by="PlatformFeature.sort_order",
    )


class PlatformFeature(RowVersionMixin, Base):
    """⑦ 平台子功能卡片表。"""

    __tablename__ = "platform_features"
    __table_args__ = (
        UniqueConstraint("platform_id", "feature_code", name="uk_pf_code"),
        MYSQL_TABLE_KWARGS,
    )

    id: Mapped[BigIntPK]
    platform_id: Mapped[int] = mapped_column(
        UBigInt,
        ForeignKey("platforms.id", ondelete="CASCADE"),
        nullable=False,
    )
    feature_code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    ref_label: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    entry_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    enabled: Mapped[int] = mapped_column(UTinyInt, nullable=False, default=1)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=utcnow_naive,
        onupdate=utcnow_naive,
    )

    platform: Mapped[Platform] = relationship(back_populates="features")


class SystemSetting(RowVersionMixin, Base):
    """⑧ 门户全局系统参数表（单行 id=1）。"""

    __tablename__ = "system_settings"
    __table_args__ = (MYSQL_TABLE_KWARGS,)

    id: Mapped[int] = mapped_column(UTinyInt, primary_key=True, default=1)
    message_types: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    manual_library_version: Mapped[int] = mapped_column(UBigInt, nullable=False, default=1)
    updated_by: Mapped[int | None] = mapped_column(
        UBigInt,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=utcnow_naive,
        onupdate=utcnow_naive,
    )


class ExternalAppRef(Base):
    """⑮ 外部应用数字链路 ID 映射表（供 Dify 收藏目标使用）。"""

    __tablename__ = "external_app_refs"
    __table_args__ = (
        UniqueConstraint("platform_code", "external_id", name="uk_ext_app_ref"),
        MYSQL_TABLE_KWARGS,
    )

    id: Mapped[BigIntPK]
    platform_code: Mapped[str] = mapped_column(String(32), nullable=False, default="dify")
    external_id: Mapped[str] = mapped_column(bin_varchar(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=utcnow_naive,
    )
