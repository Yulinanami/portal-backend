"""新闻栏目、图片元数据与文章 ORM 模型。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Index, Integer, String
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from portal.database import (
    MYSQL_TABLE_KWARGS,
    Base,
    BigIntPK,
    MediumText,
    TimestampMixin,
    UBigInt,
    UInt,
    UTCDateTime,
    UTinyInt,
    bin_varchar,
    utcnow_naive,
)


class NewsCategory(TimestampMixin, Base):
    """⑨ 新闻栏目表。"""

    __tablename__ = "news_categories"
    __table_args__ = (
        Index("ix_news_cat_vis_sort", "is_visible", "sort_order"),
        MYSQL_TABLE_KWARGS,
    )

    id: Mapped[BigIntPK]
    code: Mapped[str] = mapped_column(bin_varchar(24), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_visible: Mapped[int] = mapped_column(UTinyInt, nullable=False, default=1)
    row_version: Mapped[int] = mapped_column(UInt, nullable=False, default=1)


class NewsAsset(Base):
    """⑩ 新闻图片元数据表（文件字节落盘 Docker Volume）。"""

    __tablename__ = "news_assets"
    __table_args__ = (MYSQL_TABLE_KWARGS,)

    id: Mapped[BigIntPK]
    sha256: Mapped[str] = mapped_column(
        String(64).with_variant(mysql.CHAR(64, collation="utf8mb4_0900_bin"), "mysql"),
        nullable=False,
        unique=True,
    )
    mime: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(UInt, nullable=False)
    storage_rel_path: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=utcnow_naive,
    )


class NewsArticle(TimestampMixin, Base):
    """⑪ 新闻文章表。"""

    __tablename__ = "news_articles"
    __table_args__ = (
        Index("ix_news_pub", "status", "published_at", "id"),
        Index("ix_news_cat", "category_id", "status", "pinned", "published_at"),
        MYSQL_TABLE_KWARGS,
    )

    id: Mapped[BigIntPK]
    category_id: Mapped[int] = mapped_column(
        UBigInt,
        ForeignKey("news_categories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    summary: Mapped[str] = mapped_column(String(600), nullable=False, default="")
    body_markdown: Mapped[str] = mapped_column(MediumText, nullable=False)
    cover_asset_id: Mapped[int | None] = mapped_column(
        UBigInt,
        ForeignKey("news_assets.id", ondelete="SET NULL"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    pinned: Mapped[int] = mapped_column(UTinyInt, nullable=False, default=0)
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    author_user_id: Mapped[int | None] = mapped_column(
        UBigInt,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    author_name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    row_version: Mapped[int] = mapped_column(UInt, nullable=False, default=1)
