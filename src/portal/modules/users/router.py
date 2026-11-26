"""人员、角色与权限管理路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Request, Response

from portal.auth.session import AppSettings, CurrentAdmin, CurrentWriteAdmin, DBSession
from portal.core.pagination import slice_page
from portal.core.responses import current_request_id, ok_response
from portal.core.security import parse_if_match
from portal.modules.users.service import (
    list_people,
    role_statistics,
    save_person,
    unbind_person_identity,
)

router = APIRouter()


@router.get("/api/v1/admin/people")
async def get_people(
    _auth: CurrentAdmin,
    db: DBSession,
    settings: AppSettings,
    q: str = "",
    department: str = "",
    group: str = "",
    role: str = "",
    status: str = "",
    page: int = 1,
    page_size: int = 20,
) -> Response:
    items = await list_people(
        db,
        settings,
        q=q,
        department=department,
        group=group,
        role=role,
        status=status,
    )
    return ok_response(slice_page(items, page=page, page_size=page_size))


@router.post("/api/v1/admin/people")
async def create_person(
    auth: CurrentWriteAdmin,
    db: DBSession,
    settings: AppSettings,
    payload: dict[str, Any] = Body(...),
) -> Response:
    saved = await save_person(
        db,
        actor=auth.user,
        data=payload,
        settings=settings,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_response(saved)


@router.patch("/api/v1/admin/people/{user_id}")
async def update_person(
    user_id: int,
    request: Request,
    auth: CurrentWriteAdmin,
    db: DBSession,
    settings: AppSettings,
    payload: dict[str, Any] = Body(...),
) -> Response:
    expected = parse_if_match(request)
    saved = await save_person(
        db,
        actor=auth.user,
        data=payload,
        settings=settings,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
        user_id=user_id,
        expected_version=expected,
    )
    return ok_response(saved)


@router.post("/api/v1/admin/people/{user_id}/unbind")
async def unbind_person(
    user_id: int,
    request: Request,
    auth: CurrentWriteAdmin,
    db: DBSession,
    settings: AppSettings,
) -> Response:
    expected = parse_if_match(request)
    saved = await unbind_person_identity(
        db,
        actor=auth.user,
        user_id=user_id,
        expected_version=expected,
        settings=settings,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_response(saved)


@router.get("/api/v1/admin/roles")
async def get_roles(_auth: CurrentAdmin, db: DBSession) -> Response:
    return ok_response(await role_statistics(db))
