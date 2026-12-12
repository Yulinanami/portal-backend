"""用户主表、登录身份表与平台凭据表 ORM 模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Connection, ForeignKey, String, Text, UniqueConstraint, event
from sqlalchemy.orm import Mapped, Mapper, mapped_column, relationship

from portal.core.crypto import issuer_sha256_bytes
from portal.database import (
    MYSQL_TABLE_KWARGS,
    Base,
    BigIntPK,
    Binary32,
    RowVersionMixin,
    TimestampMixin,
    UBigInt,
    UTCDateTime,
    UTinyInt,
    bin_varchar,
)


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
