"""中心概况读写与乐观锁维护服务。"""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.security import assert_version
from portal.database import format_cst_date, utcnow_naive
from portal.models import AboutPage, User
from portal.schemas.about import AboutResponse, AboutUpdate
from portal.services.auth.service import write_audit_log


def _serialize_about(row: AboutPage) -> AboutResponse:
    return AboutResponse(
        intro_markdown=row.intro_markdown or "",
        org_markdown=row.org_markdown or "",
        updated_at=format_cst_date(row.updated_at, with_time=True, empty=""),
        row_version=int(row.row_version or 1),
    )


async def get_public_about(session: AsyncSession) -> AboutResponse:
    """读取中心概况公开页面数据。"""
    row = await session.get(AboutPage, 1)
    if row is None:
        raise HTTPException(503, "中心概况尚未初始化，请先执行初始化。")
    return _serialize_about(row)


async def save_about(
    session: AsyncSession,
    *,
    actor: User,
    payload: AboutUpdate,
    expected_version: int | None,
    request_id: str,
    client_ip: str,
) -> AboutResponse:
    """按乐观锁版本保存中心概况。"""
    intro = payload.intro_markdown
    org = payload.org_markdown

    stmt = select(AboutPage).where(AboutPage.id == 1).with_for_update()
    row = await session.scalar(stmt)
    if row is None:
        raise HTTPException(503, "中心概况尚未初始化，请先执行初始化。")
    assert_version(row.row_version, expected_version)

    row.intro_markdown = intro
    row.org_markdown = org
    row.row_version += 1
    row.updated_by = actor.id
    row.updated_at = utcnow_naive()

    await write_audit_log(
        session,
        actor_user_id=actor.id,
        actor_name=actor.name,
        action="about.update",
        object_type="about",
        object_id=1,
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail={
            "revision": int(row.row_version),
            "intro_chars": len(intro),
            "org_chars": len(org),
        },
    )
    await session.commit()
    return _serialize_about(row)
