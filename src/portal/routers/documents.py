"""操作文档库与接入指南路由。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, Response

from portal.core.responses import current_request_id, ok_envelope
from portal.core.security import parse_if_match
from portal.schemas.common import ApiResponse
from portal.schemas.documents import (
    DocumentCreate,
    DocumentExportResponse,
    DocumentImportRequest,
    DocumentImportResponse,
    DocumentListQuery,
    DocumentListResponse,
    DocumentResponse,
    DocumentSaveResponse,
    DocumentUpdate,
)
from portal.services.auth.session import CurrentAdmin, CurrentUser, CurrentWriteAdmin, DBSession
from portal.services.documents import (
    export_documents_library,
    get_document,
    import_documents_library,
    list_documents_page,
    save_single_document,
)

router = APIRouter(tags=["documents"])


@router.get("/api/v1/documents", response_model=ApiResponse[DocumentListResponse])
@router.get("/api/v1/admin/documents", response_model=ApiResponse[DocumentListResponse])
async def get_documents(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    query: Annotated[DocumentListQuery, Query()],
) -> ApiResponse[DocumentListResponse]:
    if "/admin/" in request.url.path and auth.user.role_code not in ("admin", "super_admin"):
        raise HTTPException(403, "仅管理员可以执行此操作。")
    data = await list_documents_page(db, query)
    return ok_envelope(response, data)


@router.post("/api/v1/admin/documents/import", response_model=ApiResponse[DocumentImportResponse])
async def import_documents(
    request: Request,
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: DocumentImportRequest,
) -> ApiResponse[DocumentImportResponse]:
    expected = parse_if_match(request)
    res = await import_documents_library(
        db,
        actor=auth.user,
        payload=payload,
        expected_header_rev=expected,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_envelope(response, res)


@router.get("/api/v1/admin/documents/export", response_model=DocumentExportResponse)
async def export_documents(
    response: Response,
    _auth: CurrentAdmin,
    db: DBSession,
) -> DocumentExportResponse:
    response.headers["Content-Disposition"] = 'attachment; filename="portal-documents.json"'
    response.headers["Cache-Control"] = "no-store"
    return await export_documents_library(db)


@router.get("/api/v1/documents/{document_id}", response_model=ApiResponse[DocumentResponse])
async def get_single_document(
    document_id: str,
    response: Response,
    _auth: CurrentUser,
    db: DBSession,
) -> ApiResponse[DocumentResponse]:
    return ok_envelope(response, await get_document(db, document_id))


@router.post("/api/v1/admin/documents", response_model=ApiResponse[DocumentSaveResponse])
async def create_document(
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: DocumentCreate,
) -> ApiResponse[DocumentSaveResponse]:
    saved = await save_single_document(
        db,
        actor=auth.user,
        payload=payload,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_envelope(response, saved)


@router.put(
    "/api/v1/admin/documents/{document_id}",
    response_model=ApiResponse[DocumentSaveResponse],
)
async def update_document(
    document_id: str,
    request: Request,
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: DocumentUpdate,
) -> ApiResponse[DocumentSaveResponse]:
    expected = parse_if_match(request)
    saved = await save_single_document(
        db,
        actor=auth.user,
        payload=payload,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
        expected_version=expected,
        document_id=document_id,
    )
    return ok_envelope(response, saved)
