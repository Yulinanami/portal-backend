"""中心概况读写与乐观锁维护服务。"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.auth.service import write_audit_log
from portal.core.db import utcnow_naive
from portal.core.security import assert_version
from portal.db.models import AboutPage, User
from portal.modules.news.service import stamp_beijing

MAX_INTRO_CHARS = 20_000
MAX_ORG_CHARS = 50_000


def _serialize_about(row: AboutPage) -> dict[str, Any]:
    return {
        "intro_markdown": row.intro_markdown or "",
        "org_markdown": row.org_markdown or "",
        "updated_at": stamp_beijing(row.updated_at),
        "row_version": int(row.row_version or 1),
    }


async def get_public_about(session: AsyncSession) -> dict[str, Any]:
    row = await session.get(AboutPage, 1)
    if row is None:
        raise HTTPException(503, "中心概况尚未初始化，请先执行初始化。")
    return _serialize_about(row)


async def save_about(
    session: AsyncSession,
    *,
    actor: User,
    data: dict[str, Any],
    expected_version: int | None,
    request_id: str,
    client_ip: str,
) -> dict[str, Any]:
    intro = str(data.get("intro_markdown") or "")
    org = str(data.get("org_markdown") or "")
    if not intro.strip():
        raise HTTPException(400, "中心概况简介不能为空。")
    if len(intro) > MAX_INTRO_CHARS:
        raise HTTPException(400, "中心概况简介不能超过 20000 字符。")
    if len(org) > MAX_ORG_CHARS:
        raise HTTPException(400, "组织架构情况不能超过 50000 字符。")

    use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
    stmt = select(AboutPage).where(AboutPage.id == 1)
    if use_for_update:
        stmt = stmt.with_for_update()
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
