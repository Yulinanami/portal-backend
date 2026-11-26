"""中心概况公开与管理员路由。"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from portal.auth.session import CurrentWriteAdmin, DBSession, OptionalAuth
from portal.core.responses import current_request_id, ok_response
from portal.core.security import parse_if_match
from portal.modules.about.schemas import AboutIn
from portal.modules.about.service import get_public_about, save_about
from portal.modules.news.router import PUBLIC_META, SHORT_CACHE

router = APIRouter()


@router.get("/api/v1/about")
async def get_about(db: DBSession) -> Response:
    return ok_response(await get_public_about(db), meta=PUBLIC_META, cache_control=SHORT_CACHE)


@router.get("/api/v1/about/context")
async def about_context(auth: OptionalAuth) -> Response:
    if auth is None:
        return ok_response(
            {"signed_in": False, "can_edit": False, "csrf_token": ""},
            meta=PUBLIC_META,
        )
    is_admin = auth.user.role_code in ("admin", "super_admin")
    return ok_response(
        {
            "signed_in": True,
            "can_edit": is_admin,
            "csrf_token": str(auth.session.get("csrf_token") or "") if is_admin else "",
        },
        meta=PUBLIC_META,
    )


@router.put("/api/v1/admin/about")
async def update_about(
    request: Request,
    auth: CurrentWriteAdmin,
    db: DBSession,
    payload: AboutIn,
) -> Response:
    expected = parse_if_match(request)
    saved = await save_about(
        db,
        actor=auth.user,
        data=payload.model_dump(),
        expected_version=expected,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_response(saved)
