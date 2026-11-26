"""操作手册、接入文档、历史版本与导入导出服务。"""

from __future__ import annotations

import re
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.auth.service import write_audit_log
from portal.core.constants import DOCUMENT_MODULES
from portal.core.db import format_cst_date, utcnow_naive
from portal.core.security import assert_version
from portal.db.models import Manual, ManualVersion, SystemSetting, User

DOC_ID_RE = re.compile(r"^[a-z0-9-]{1,64}$")
MAX_DOCS = 100


def serialize_document(row: Manual) -> dict[str, Any]:
    return {
        "id": row.id,
        "module": row.module_code,
        "title": row.title,
        "kind": "接入文档" if row.kind == "api" else "操作指南",
        "markdown": row.markdown,
        "refs": row.refs,
        "updated": format_cst_date(row.updated_at),
        "row_version": int(row.row_version),
    }


def validate_document_payload(data: dict[str, Any]) -> None:
    doc_id = data.get("id")
    if not isinstance(doc_id, str) or not DOC_ID_RE.fullmatch(doc_id):
        raise HTTPException(422, "文档 ID 不正确或超过64字符。")
    mod = data.get("module")
    kind = data.get("kind")
    if (
        not isinstance(mod, str)
        or mod not in DOCUMENT_MODULES
        or not isinstance(kind, str)
        or kind not in ("操作指南", "接入文档")
    ):
        raise HTTPException(422, "文档所属平台或类型不正确。")
    if doc_id == "model-api" and mod != "model":
        raise HTTPException(422, "模型接入文档必须属于模型服务。")
    for field, limit in (("title", 120), ("markdown", 150_000)):
        val = data.get(field)
        if not isinstance(val, str) or not (0 < len(val.strip()) <= limit):
            raise HTTPException(422, "文档标题或正文为空或过长。")
    refs = data.get("refs", "")
    if not isinstance(refs, str) or len(refs) > 10_000:
        raise HTTPException(422, "文档来源不正确。")


async def _library_revision(session: AsyncSession) -> int:
    sys_row = await session.get(SystemSetting, 1)
    if sys_row is None:
        raise HTTPException(503, "门户配置尚未初始化。")
    return int(sys_row.manual_library_version)


async def list_documents(
    session: AsyncSession,
    *,
    q: str = "",
    module: str = "",
    kind: str = "",
) -> tuple[list[dict[str, Any]], int]:
    rows = list(
        (
            await session.scalars(
                select(Manual).order_by(Manual.module_code.asc(), Manual.id.asc())
            )
        ).all()
    )
    items = [serialize_document(r) for r in rows]
    q_norm = q.strip().casefold()
    if q_norm:
        items = [d for d in items if q_norm in (d["title"] + d["markdown"]).casefold()]
    if module:
        items = [d for d in items if d["module"] == module]
    if kind:
        items = [d for d in items if d["kind"] == kind]
    lib_rev = await _library_revision(session)
    return items, lib_rev


async def get_document(session: AsyncSession, doc_id: str) -> dict[str, Any]:
    row = await session.get(Manual, doc_id)
    if row is None:
        raise HTTPException(404, "文档不存在。")
    return serialize_document(row)


async def _upsert_document_in_tx(
    session: AsyncSession,
    *,
    actor: User,
    data: dict[str, Any],
    request_id: str,
    client_ip: str,
    expected_version: int | None,
    importing: bool,
    force_update: bool | None = None,
) -> Manual:
    use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
    sys_stmt = select(SystemSetting).where(SystemSetting.id == 1)
    if use_for_update:
        sys_stmt = sys_stmt.with_for_update()
    sys_row = await session.scalar(sys_stmt)
    if sys_row is None:
        raise HTTPException(503, "门户配置尚未初始化。")

    raw_id = data.get("id")
    if not isinstance(raw_id, str) or not DOC_ID_RE.fullmatch(raw_id):
        raise HTTPException(422, "文档 ID 不正确或超过64字符。")

    man_stmt = select(Manual).where(Manual.id == raw_id)
    if use_for_update:
        man_stmt = man_stmt.with_for_update()
    old = await session.scalar(man_stmt)

    if force_update is False and old is not None:
        raise HTTPException(409, "文档已存在。")
    if force_update is True and old is None:
        raise HTTPException(404, "文档不存在。")

    if old is not None and not importing:
        # 既有文档的 title、module 与 kind 保持不可变（对齐 test_documents.py）。
        data = {
            **data,
            "id": old.id,
            "title": old.title,
            "module": old.module_code,
            "kind": "接入文档" if old.kind == "api" else "操作指南",
        }
    validate_document_payload(data)

    if old is not None and not importing:
        assert_version(old.row_version, expected_version)
    if old is None and expected_version is not None and not importing:
        raise HTTPException(404, "文档不存在。")

    now = utcnow_naive()
    title = str(data["title"]).strip()
    mod = str(data["module"])
    kind_code = "api" if data["kind"] == "接入文档" else "guide"
    markdown = str(data["markdown"])
    refs = str(data.get("refs") or "")

    if old is not None:
        old.module_code = mod
        old.title = title
        old.kind = kind_code
        old.markdown = markdown
        old.refs = refs
        old.row_version += 1
        old.updated_by = actor.id
        old.updated_at = now
        manual = old
        revision = int(old.row_version)
    else:
        total = int((await session.scalar(select(func.count(Manual.id)))) or 0)
        if total >= MAX_DOCS:
            raise HTTPException(422, f"文档库最多{MAX_DOCS}篇。")
        manual = Manual(
            id=str(data["id"]),
            module_code=mod,
            title=title,
            kind=kind_code,
            markdown=markdown,
            refs=refs,
            row_version=1,
            updated_by=actor.id,
            created_at=now,
            updated_at=now,
        )
        session.add(manual)
        await session.flush()
        revision = 1

    session.add(
        ManualVersion(
            manual_id=manual.id,
            version=revision,
            title=title,
            module_code=mod,
            kind=kind_code,
            markdown=markdown,
            refs=refs,
            updated_by=actor.id,
            created_at=now,
        )
    )
    sys_row.manual_library_version += 1
    sys_row.updated_at = now

    await write_audit_log(
        session,
        actor_user_id=actor.id,
        actor_name=actor.name,
        action="documents.save",
        object_type="document",
        object_id=manual.id,
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail={"title": title, "module": mod, "kind": data["kind"], "version": revision},
    )
    return manual


async def save_single_document(
    session: AsyncSession,
    *,
    actor: User,
    data: dict[str, Any],
    request_id: str,
    client_ip: str,
    expected_version: int | None = None,
    document_id: str = "",
) -> dict[str, Any]:
    if document_id and data.get("id") != document_id:
        raise HTTPException(422, "文档 ID 与请求路径不一致。")
    manual = await _upsert_document_in_tx(
        session,
        actor=actor,
        data=data,
        request_id=request_id,
        client_ip=client_ip,
        expected_version=expected_version,
        importing=False,
        force_update=bool(document_id),
    )
    await session.commit()
    res = serialize_document(manual)
    res["library_revision"] = await _library_revision(session)
    return res


async def import_documents_library(
    session: AsyncSession,
    *,
    actor: User,
    data: dict[str, Any],
    expected_header_rev: int | None,
    request_id: str,
    client_ip: str,
) -> dict[str, Any]:
    docs_in = data.get("documents")
    if (
        data.get("schema_version") != 1
        or not isinstance(docs_in, list)
        or len(docs_in) > MAX_DOCS
    ):
        raise HTTPException(422, "文档库格式不正确。")

    use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
    sys_stmt = select(SystemSetting).where(SystemSetting.id == 1)
    if use_for_update:
        sys_stmt = sys_stmt.with_for_update()
    sys_row = await session.scalar(sys_stmt)
    if sys_row is None:
        raise HTTPException(503, "门户配置尚未初始化。")

    expected_rev = expected_header_rev
    if expected_rev is None:
        raw_rev = data.get("expected_library_revision", data.get("library_revision"))
        if raw_rev is not None:
            expected_rev = int(raw_rev)
    assert_version(sys_row.manual_library_version, expected_rev)

    seen_ids: set[str] = set()
    for item in docs_in:
        if not isinstance(item, dict):
            raise HTTPException(422, "文档格式不正确。")
        validate_document_payload(item)
        doc_id = str(item["id"])
        if doc_id in seen_ids:
            raise HTTPException(422, "导入的文档 ID 重复。")
        seen_ids.add(doc_id)

    for item in docs_in:
        await _upsert_document_in_tx(
            session,
            actor=actor,
            data=item,
            request_id=request_id,
            client_ip=client_ip,
            expected_version=None,
            importing=True,
            force_update=None,
        )

    await session.commit()
    all_docs, lib_rev = await list_documents(session)
    return {"documents": all_docs, "library_revision": lib_rev}
