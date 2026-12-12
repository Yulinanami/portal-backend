"""个人收藏、消息通知、同步游标、审计日志与算力 FAQ 点击 ORM 模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from portal.database import (
    MYSQL_TABLE_KWARGS,
    Base,
    BigIntPK,
    UBigInt,
    UTCDateTime,
    UTinyInt,
    utcnow_naive,
)


class UserFavorite(Base):
    """⑯ 用户收藏表。"""

    __tablename__ = "user_favorites"
    __table_args__ = (MYSQL_TABLE_KWARGS,)

    user_id: Mapped[int] = mapped_column(
        UBigInt,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    app_ref_id: Mapped[int] = mapped_column(
        UBigInt,
        ForeignKey("external_app_refs.id", ondelete="CASCADE"),
        primary_key=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=utcnow_naive,
    )


class Notification(Base):
    """⑰ 个人消息通知收件箱表。"""

    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint(
            "source_system",
            "source_event_id",
            "recipient_user_id",
            name="uk_notif_event",
        ),
        Index("ix_notif_inbox", "recipient_user_id", "retracted", "read_at", "occurred_at"),
        MYSQL_TABLE_KWARGS,
    )

    id: Mapped[BigIntPK]
    source_system: Mapped[str] = mapped_column(String(32), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    recipient_user_id: Mapped[int] = mapped_column(
        UBigInt,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    object_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    business_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    detail_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    retracted: Mapped[int] = mapped_column(UTinyInt, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=utcnow_naive,
    )


class AuditLog(Base):
    """⑱ 系统与安全审计日志表。"""

    __tablename__ = "audit_logs"
    __table_args__ = (MYSQL_TABLE_KWARGS,)

    id: Mapped[BigIntPK]
    actor_user_id: Mapped[int | None] = mapped_column(
        UBigInt,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    actor_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    object_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    object_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    result: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=utcnow_naive,
        index=True,
    )


class NotificationSyncCursor(Base):
    """⑲ 个人消息增量同步游标表。"""

    __tablename__ = "notification_sync_cursors"
    __table_args__ = (
        UniqueConstraint("source_system", "user_id", name="uk_notif_sync_cursor"),
        MYSQL_TABLE_KWARGS,
    )

    id: Mapped[BigIntPK]
    source_system: Mapped[str] = mapped_column(String(32), nullable=False)
    user_id: Mapped[int] = mapped_column(
        UBigInt,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    cursor: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        nullable=False,
        default=utcnow_naive,
        onupdate=utcnow_naive,
    )


class ComputeFaqClick(Base):
    """⑳ 算力申请常见问题点击计数表。"""

    __tablename__ = "compute_application_faq_clicks"
    __table_args__ = (MYSQL_TABLE_KWARGS,)

    question_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    click_count: Mapped[int] = mapped_column(UBigInt, nullable=False, default=0)
