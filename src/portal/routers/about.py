"""中心概况公开与管理员路由。"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from portal.core.responses import PUBLIC_META, SHORT_CACHE, current_request_id, ok_envelope
from portal.core.security import parse_if_match
from portal.schemas.about import AboutResponse, AboutUpdate
from portal.schemas.common import ApiResponse, PublicContextResponse
from portal.services.about import get_public_about, save_about
from portal.services.auth.session import CurrentWriteAdmin, DBSession, OptionalAuth, public_context

router = APIRouter(tags=["about"])


@router.get("/api/v1/about", response_model=ApiResponse[AboutResponse])
async def get_about(response: Response, db: DBSession) -> ApiResponse[AboutResponse]:
    return ok_envelope(
        response,
        await get_public_about(db),
        meta=PUBLIC_META,
        cache_control=SHORT_CACHE,
    )


@router.get("/api/v1/about/context", response_model=ApiResponse[PublicContextResponse])
async def about_context(
    response: Response,
    auth: OptionalAuth,
) -> ApiResponse[PublicContextResponse]:
    return ok_envelope(response, public_context(auth), meta=PUBLIC_META)


@router.put("/api/v1/admin/about", response_model=ApiResponse[AboutResponse])
async def update_about(
    request: Request,
    response: Response,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: AboutUpdate,
) -> ApiResponse[AboutResponse]:
    expected = parse_if_match(request)
    saved = await save_about(
        db,
        actor=auth.user,
        payload=payload,
        expected_version=expected,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_envelope(response, saved)
