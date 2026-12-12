"""中心概况与操作文档库 ORM 模型。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from portal.database import (
    MYSQL_TABLE_KWARGS,
    Base,
    BigIntPK,
    MediumText,
    RowVersionMixin,
    TimestampMixin,
    UBigInt,
    UInt,
    UTCDateTime,
    UTinyInt,
    bin_varchar,
    utcnow_naive,
)


class AboutPage(Base):
    """⑫ 中心概况表（单行 id=1）。"""

    __tablename__ = "about_pages"
    __table_args__ = (MYSQL_TABLE_KWARGS,)

    id: Mapped[int] = mapped_column(UTinyInt, primary_key=True, default=1)
    intro_markdown: Mapped[str] = mapped_column(MediumText, nullable=False)
    org_markdown: Mapped[str] = mapped_column(MediumText, nullable=False)
    row_version: Mapped[int] = mapped_column(UInt, nullable=False, default=1)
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


class Manual(RowVersionMixin, TimestampMixin, Base):
    """⑬ 操作文档与接入指南主表。"""

    __tablename__ = "manuals"
    __table_args__ = (MYSQL_TABLE_KWARGS,)

    id: Mapped[str] = mapped_column(bin_varchar(64), primary_key=True)
    module_code: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    markdown: Mapped[str] = mapped_column(MediumText, nullable=False)
    refs: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_by: Mapped[int | None] = mapped_column(
        UBigInt,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )


class ManualVersion(Base):
    """⑭ 操作文档版本快照表。"""

    __tablename__ = "manual_versions"
    __table_args__ = (
        UniqueConstraint("manual_id", "version", name="uk_manual_ver"),
        MYSQL_TABLE_KWARGS,
    )

    id: Mapped[BigIntPK]
    manual_id: Mapped[str] = mapped_column(
        bin_varchar(64),
        ForeignKey("manuals.id", ondelete="CASCADE"),
        nullable=False,
    )
    version: Mapped[int] = mapped_column(UBigInt, nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    module_code: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    markdown: Mapped[str] = mapped_column(MediumText, nullable=False)
    refs: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_by: Mapped[int | None] = mapped_column(
        UBigInt,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=utcnow_naive,
    )
