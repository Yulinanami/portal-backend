"""操作文档库与接入指南路由。"""

from __future__ import annotations

import orjson
from fastapi import APIRouter, HTTPException, Request, Response

from portal.auth.session import CurrentAdmin, CurrentUser, CurrentWriteAdmin, DBSession
from portal.core.pagination import slice_page
from portal.core.responses import current_request_id, ok_response
from portal.core.security import parse_if_match
from portal.modules.documents.schemas import DocumentImportIn, DocumentIn
from portal.modules.documents.service import (
    get_document,
    import_documents_library,
    list_documents,
    save_single_document,
)

router = APIRouter()


@router.get("/api/v1/documents")
@router.get("/api/v1/admin/documents")
async def get_documents(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    q: str = "",
    module: str = "",
    kind: str = "",
    page: int = 1,
    page_size: int = 20,
) -> Response:
    if "/admin/" in request.url.path and auth.user.role_code not in ("admin", "super_admin"):
        raise HTTPException(403, "仅管理员可以执行此操作。")
    items, lib_rev = await list_documents(db, q=q, module=module, kind=kind)
    paged = slice_page(items, page=page, page_size=page_size)
    return ok_response(
        {
            **paged,
            "documents": paged["items"],
            "schema_version": 1,
            "library_revision": lib_rev,
        }
    )


@router.post("/api/v1/admin/documents/import")
async def import_documents(
    request: Request,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: DocumentImportIn,
) -> Response:
    expected = parse_if_match(request)
    res = await import_documents_library(
        db,
        actor=auth.user,
        data=payload.model_dump(),
        expected_header_rev=expected,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_response(res)


@router.get("/api/v1/admin/documents/export")
async def export_documents(_auth: CurrentAdmin, db: DBSession) -> Response:
    items, lib_rev = await list_documents(db)
    body = orjson.dumps(
        {
            "schema_version": 1,
            "documents": items,
            "library_revision": lib_rev,
        }
    )
    return Response(
        content=body,
        media_type="application/json",
        headers={
            "Content-Disposition": 'attachment; filename="portal-documents.json"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/v1/documents/{document_id}")
async def get_single_document(
    document_id: str,
    _auth: CurrentUser,
    db: DBSession,
) -> Response:
    return ok_response(await get_document(db, document_id))


@router.post("/api/v1/admin/documents")
async def create_document(
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: DocumentIn,
) -> Response:
    saved = await save_single_document(
        db,
        actor=auth.user,
        data=payload.model_dump(),
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_response(saved)


@router.put("/api/v1/admin/documents/{document_id}")
async def update_document(
    document_id: str,
    request: Request,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: DocumentIn,
) -> Response:
    expected = parse_if_match(request)
    saved = await save_single_document(
        db,
        actor=auth.user,
        data=payload.model_dump(),
        request_id=current_request_id(),
        client_ip=auth.client_ip,
        expected_version=expected,
        document_id=document_id,
    )
    return ok_response(saved)
