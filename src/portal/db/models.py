"""AI4S 统一门户新后端 18 张核心业务表的 SQLAlchemy 2.0 ORM 定义。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Connection,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, Mapper, mapped_column, relationship

from portal.core.crypto import issuer_sha256_bytes
from portal.core.db import utcnow_naive
from portal.db.base import (
    Base,
    BigIntPK,
    Binary32,
    MediumText,
    RowVersionMixin,
    TimestampMixin,
    UBigInt,
    UInt,
    UTCDateTime,
    UTinyInt,
    bin_varchar,
)

MYSQL_TABLE_KWARGS: dict[str, str] = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_0900_ai_ci",
}


class Department(TimestampMixin, Base):
    """① 部门表。"""

    __tablename__ = "departments"
    __table_args__ = (MYSQL_TABLE_KWARGS,)

    id: Mapped[BigIntPK]
    code: Mapped[str] = mapped_column(bin_varchar(64), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")


class ResearchGroup(TimestampMixin, Base):
    """② 课题组表。"""

    __tablename__ = "research_groups"
    __table_args__ = (MYSQL_TABLE_KWARGS,)

    id: Mapped[BigIntPK]
    department_id: Mapped[int | None] = mapped_column(
        UBigInt,
        ForeignKey("departments.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    code: Mapped[str] = mapped_column(bin_varchar(64), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")


class User(RowVersionMixin, TimestampMixin, Base):
    """③ 门户人员主表（剥离登录身份与外部平台令牌）。"""

    __tablename__ = "users"
    __table_args__ = (MYSQL_TABLE_KWARGS,)

    id: Mapped[BigIntPK]
    employee_no: Mapped[str | None] = mapped_column(bin_varchar(64), nullable=True, unique=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    department_id: Mapped[int | None] = mapped_column(
        UBigInt,
        ForeignKey("departments.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    primary_group_id: Mapped[int | None] = mapped_column(
        UBigInt,
        ForeignKey("research_groups.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    job_title_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    role_code: Mapped[str] = mapped_column(String(32), nullable=False, default="researcher")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    authz_revision: Mapped[int] = mapped_column(UBigInt, nullable=False, default=1)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    identities: Mapped[list[UserAuthIdentity]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    platform_credentials: Mapped[list[UserPlatformCredential]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )


class UserAuthIdentity(TimestampMixin, Base):
    """④ 登录认证方式表（彻底隔离本地密码账号与外部 SSO/OIDC）。"""

    __tablename__ = "user_auth_identities"
    __table_args__ = (
        UniqueConstraint("auth_type", "issuer_hash", "subject", name="uk_auth_ext"),
        UniqueConstraint("auth_type", "username", name="uk_auth_local"),
        MYSQL_TABLE_KWARGS,
    )

    id: Mapped[BigIntPK]
    user_id: Mapped[int] = mapped_column(
        UBigInt,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    auth_type: Mapped[str] = mapped_column(String(24), nullable=False)
    issuer: Mapped[str | None] = mapped_column(String(512), nullable=True)
    issuer_hash: Mapped[bytes | None] = mapped_column(Binary32, nullable=True)
    subject: Mapped[str | None] = mapped_column(bin_varchar(128), nullable=True)
    username: Mapped[str | None] = mapped_column(bin_varchar(128), nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    is_verified: Mapped[int] = mapped_column(UTinyInt, nullable=False, default=1)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    user: Mapped[User] = relationship(back_populates="identities")


@event.listens_for(UserAuthIdentity, "before_insert")
@event.listens_for(UserAuthIdentity, "before_update")
def _sync_identity_issuer_hash(
    _mapper: Mapper[Any],
    _connection: Connection,
    target: UserAuthIdentity,
) -> None:
    target.issuer_hash = issuer_sha256_bytes(target.issuer)


class UserPlatformCredential(TimestampMixin, Base):
    """⑤ 用户绑定的平台凭据表（Fernet 加密存储，改工号同事务清除）。"""

    __tablename__ = "user_platform_credentials"
    __table_args__ = (
        UniqueConstraint("user_id", "platform_code", name="uk_user_plat"),
        MYSQL_TABLE_KWARGS,
    )

    id: Mapped[BigIntPK]
    user_id: Mapped[int] = mapped_column(
        UBigInt,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    platform_code: Mapped[str] = mapped_column(String(32), nullable=False)
    external_user_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    bound_employee_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bound_origin: Mapped[str] = mapped_column(String(255), nullable=False)
    encrypted_secret: Mapped[str] = mapped_column(Text, nullable=False)

    user: Mapped[User] = relationship(back_populates="platform_credentials")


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
    """⑰ 个人消息通知收件箱表（直接内含 read_at，省略独立已读关联表）。"""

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
    """⑱ 系统与安全审计日志表（含真实客户端 IP）。"""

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
    """⑲ 个人消息增量同步游标表（按源系统与用户记录 sync_cursor）。"""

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


__all__ = [
    "Department",
    "ResearchGroup",
    "User",
    "UserAuthIdentity",
    "UserPlatformCredential",
    "Platform",
    "PlatformFeature",
    "SystemSetting",
    "NewsCategory",
    "NewsAsset",
    "NewsArticle",
    "AboutPage",
    "Manual",
    "ManualVersion",
    "ExternalAppRef",
    "UserFavorite",
    "Notification",
    "NotificationSyncCursor",
    "ComputeFaqClick",
    "AuditLog",
]
