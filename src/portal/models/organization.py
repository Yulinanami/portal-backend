"""组织架构表：部门与课题组 ORM 模型。"""

from __future__ import annotations

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from portal.database import (
    MYSQL_TABLE_KWARGS,
    Base,
    BigIntPK,
    TimestampMixin,
    UBigInt,
    bin_varchar,
)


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
