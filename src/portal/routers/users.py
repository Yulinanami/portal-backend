"""人员、角色与权限管理路由。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from portal.core.responses import current_request_id, ok_envelope
from portal.core.security import parse_if_match
from portal.schemas.auth import PersonResponse
from portal.schemas.common import ApiResponse
from portal.schemas.users import (
    PeopleListResponse,
    PeopleQuery,
    PersonCreate,
    PersonUpdate,
    RoleListResponse,
)
from portal.services.auth.session import (
    AppSettings,
    CurrentAdmin,
    CurrentWriteAdmin,
    DBSession,
)
from portal.services.users import (
    list_people,
    role_statistics,
    save_person,
    unbind_person_identity,
)

router = APIRouter(tags=["users"])


@router.get("/api/v1/admin/people", response_model=ApiResponse[PeopleListResponse])
async def get_people(
    response: Response,
    _auth: CurrentAdmin,
    db: DBSession,
    settings: AppSettings,
    query: Annotated[PeopleQuery, Query()],
) -> ApiResponse[PeopleListResponse]:
    data = await list_people(db, settings, query)
    return ok_envelope(response, data)


@router.post("/api/v1/admin/people", response_model=ApiResponse[PersonResponse])
async def create_person(
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    settings: AppSettings,
    payload: PersonCreate,
) -> ApiResponse[PersonResponse]:
    saved = await save_person(
        db,
        actor=auth.user,
        payload=payload,
        settings=settings,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_envelope(response, saved)


@router.patch("/api/v1/admin/people/{user_id}", response_model=ApiResponse[PersonResponse])
async def update_person(
    user_id: int,
    request: Request,
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    settings: AppSettings,
    payload: PersonUpdate,
) -> ApiResponse[PersonResponse]:
    expected = parse_if_match(request)
    saved = await save_person(
        db,
        actor=auth.user,
        payload=payload,
        settings=settings,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
        user_id=user_id,
        expected_version=expected,
    )
    return ok_envelope(response, saved)


@router.post("/api/v1/admin/people/{user_id}/unbind", response_model=ApiResponse[PersonResponse])
async def unbind_person(
    user_id: int,
    request: Request,
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    settings: AppSettings,
) -> ApiResponse[PersonResponse]:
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
    return ok_envelope(response, saved)


@router.get("/api/v1/admin/roles", response_model=ApiResponse[RoleListResponse])
async def get_roles(
    response: Response,
    _auth: CurrentAdmin,
    db: DBSession,
) -> ApiResponse[RoleListResponse]:
    return ok_envelope(response, await role_statistics(db))
