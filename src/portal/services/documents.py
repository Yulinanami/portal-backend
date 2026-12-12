"""操作手册、接入文档、历史版本与导入导出服务。"""

from __future__ import annotations

from typing import Literal

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.pagination import slice_page_items
from portal.core.security import assert_version
from portal.database import format_cst_date, utcnow_naive
from portal.models import Manual, ManualVersion, SystemSetting, User
from portal.schemas.documents import (
    MAX_DOCS,
    DocumentCreate,
    DocumentExportResponse,
    DocumentImportRequest,
    DocumentImportResponse,
    DocumentListQuery,
    DocumentListResponse,
    DocumentResponse,
    DocumentSaveResponse,
)
from portal.services.auth.service import write_audit_log


def serialize_document(row: Manual) -> DocumentResponse:
    """将文档 ORM 行转换为标准文档视图模型。"""
    kind_label: Literal["操作指南", "接入文档"] = (
        "接入文档" if row.kind == "api" else "操作指南"
    )
    return DocumentResponse(
        id=row.id,
        module=row.module_code,
        title=row.title,
        kind=kind_label,
        markdown=row.markdown,
        refs=row.refs,
        updated=format_cst_date(row.updated_at),
        row_version=int(row.row_version),
    )


async def _library_revision(session: AsyncSession) -> int:
    sys_row = await session.get(SystemSetting, 1)
    if sys_row is None:
        raise HTTPException(503, "门户配置尚未初始化。")
    return int(sys_row.manual_library_version)


async def _list_all_documents(
    session: AsyncSession,
    *,
    q: str = "",
    module: str = "",
    kind: str = "",
) -> tuple[list[DocumentResponse], int]:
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
        items = [d for d in items if q_norm in (d.title + d.markdown).casefold()]
    if module:
        items = [d for d in items if d.module == module]
    if kind:
        items = [d for d in items if d.kind == kind]
    lib_rev = await _library_revision(session)
    return items, lib_rev


async def list_documents_page(
    session: AsyncSession,
    query: DocumentListQuery,
) -> DocumentListResponse:
    """分页筛选文档库，同时保留全量字段与全局版本号。"""
    items, lib_rev = await _list_all_documents(
        session,
        q=query.q,
        module=query.module,
        kind=query.kind,
    )
    paged, page, page_size, total = slice_page_items(
        items,
        page=query.page,
        page_size=query.page_size,
        default_size=20,
        max_size=100,
    )
    return DocumentListResponse(
        items=paged,
        documents=paged,
        page=page,
        page_size=page_size,
        total=total,
        schema_version=1,
        library_revision=lib_rev,
    )


async def export_documents_library(session: AsyncSession) -> DocumentExportResponse:
    """导出全量操作文档库 JSON。"""
    docs, lib_rev = await _list_all_documents(session)
    return DocumentExportResponse(
        schema_version=1,
        documents=docs,
        library_revision=lib_rev,
    )


async def get_document(session: AsyncSession, doc_id: str) -> DocumentResponse:
    """读取单篇操作文档或接入文档。"""
    row = await session.get(Manual, doc_id)
    if row is None:
        raise HTTPException(404, "文档不存在。")
    return serialize_document(row)


async def _upsert_document_in_tx(
    session: AsyncSession,
    *,
    actor: User,
    payload: DocumentCreate,
    request_id: str,
    client_ip: str,
    expected_version: int | None,
    importing: bool,
    force_update: bool | None = None,
) -> Manual:
    sys_stmt = select(SystemSetting).where(SystemSetting.id == 1).with_for_update()
    sys_row = await session.scalar(sys_stmt)
    if sys_row is None:
        raise HTTPException(503, "门户配置尚未初始化。")

    raw_id = payload.id
    man_stmt = select(Manual).where(Manual.id == raw_id).with_for_update()
    old = await session.scalar(man_stmt)

    if force_update is False and old is not None:
        raise HTTPException(409, "文档已存在。")
    if force_update is True and old is None:
        raise HTTPException(404, "文档不存在。")

    if old is not None and not importing:
        mod = old.module_code
        title = old.title
        kind_label: Literal["操作指南", "接入文档"] = (
            "接入文档" if old.kind == "api" else "操作指南"
        )
    else:
        mod = payload.module
        title = payload.title
        kind_label = payload.kind
    if raw_id == "model-api" and mod != "model":
        raise HTTPException(422, "模型接入文档必须属于模型服务。")

    if old is not None and not importing:
        assert_version(old.row_version, expected_version)
    if old is None and expected_version is not None and not importing:
        raise HTTPException(404, "文档不存在。")

    now = utcnow_naive()
    kind_code = "api" if kind_label == "接入文档" else "guide"
    markdown = payload.markdown
    refs = payload.refs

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
            id=raw_id,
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
        detail={"title": title, "module": mod, "kind": kind_label, "version": revision},
    )
    return manual


async def save_single_document(
    session: AsyncSession,
    *,
    actor: User,
    payload: DocumentCreate,
    request_id: str,
    client_ip: str,
    expected_version: int | None = None,
    document_id: str = "",
) -> DocumentSaveResponse:
    """新增或更新单篇文档，记录版本历史并推进全局修订号。"""
    if document_id and payload.id != document_id:
        raise HTTPException(422, "文档 ID 与请求路径不一致。")
    manual = await _upsert_document_in_tx(
        session,
        actor=actor,
        payload=payload,
        request_id=request_id,
        client_ip=client_ip,
        expected_version=expected_version,
        importing=False,
        force_update=bool(document_id),
    )
    await session.commit()
    base = serialize_document(manual)
    lib_rev = await _library_revision(session)
    return DocumentSaveResponse(**base.model_dump(), library_revision=lib_rev)


async def import_documents_library(
    session: AsyncSession,
    *,
    actor: User,
    payload: DocumentImportRequest,
    expected_header_rev: int | None,
    request_id: str,
    client_ip: str,
) -> DocumentImportResponse:
    """按文档库全局乐观锁批量导入并更新文档。"""
    sys_stmt = select(SystemSetting).where(SystemSetting.id == 1).with_for_update()
    sys_row = await session.scalar(sys_stmt)
    if sys_row is None:
        raise HTTPException(503, "门户配置尚未初始化。")

    expected_rev = expected_header_rev
    if expected_rev is None:
        raw_rev = (
            payload.expected_library_revision
            if payload.expected_library_revision is not None
            else payload.library_revision
        )
        if raw_rev is not None:
            expected_rev = raw_rev
    assert_version(sys_row.manual_library_version, expected_rev)

    for item in payload.documents:
        await _upsert_document_in_tx(
            session,
            actor=actor,
            payload=item,
            request_id=request_id,
            client_ip=client_ip,
            expected_version=None,
            importing=True,
            force_update=None,
        )

    await session.commit()
    all_docs, lib_rev = await _list_all_documents(session)
    return DocumentImportResponse(documents=all_docs, library_revision=lib_rev)
