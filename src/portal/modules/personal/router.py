"""个人中心、消息通知与操作日志路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response

from portal.auth.session import (
    AppSettings,
    CacheRedis,
    CurrentUser,
    CurrentWriteUser,
    DBSession,
)
from portal.core.pagination import slice_page
from portal.core.responses import current_request_id, ok_response
from portal.modules.personal.service import (
    list_user_messages,
    mark_messages_read,
    personal_overview_payload,
    query_operation_logs,
)

router = APIRouter()


@router.get("/api/v1/personal/records")
async def personal_records(
    _auth: CurrentUser,
    page: int = 1,
    page_size: int = 20,
) -> Response:
    paged = slice_page([], page=page, page_size=page_size)
    return ok_response({**paged, "summary": {"records": 0, "results": 0}})


@router.get("/api/v1/personal/home")
async def personal_home(auth: CurrentUser, db: DBSession) -> Response:
    msgs = await list_user_messages(
        db,
        user_id=auth.user.id,
        owner_person_id=str(auth.person["id"]),
    )
    return ok_response(
        {
            "records": [],
            "messages": msgs,
            "summary": {
                "records": 0,
                "results": 0,
                "unread": sum(1 for m in msgs if not m["read"]),
            },
        }
    )


@router.get("/api/v1/personal/overview")
async def personal_overview(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    days: int = 30,
) -> Response:
    if days not in (7, 30):
        raise HTTPException(400, "days 只支持 7 或 30。")
    data = await personal_overview_payload(
        session=db,
        actor=auth.user,
        days=days,
        params=dict(request.query_params),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(data)


@router.get("/api/v1/messages")
async def get_messages(
    auth: CurrentUser,
    db: DBSession,
    kind: str = "",
    read: str = "",
    page: int = 1,
    page_size: int = 20,
) -> Response:
    if read not in ("", "全部", "true", "false", "read", "unread", "已读", "未读"):
        raise HTTPException(400, "已读筛选不正确。")
    items = await list_user_messages(
        db,
        user_id=auth.user.id,
        owner_person_id=str(auth.person["id"]),
    )
    unread = sum(1 for m in items if not m["read"])
    if kind and kind != "全部":
        items = [m for m in items if m["kind"] == kind]
    if read and read != "全部":
        want_read = read in ("true", "read", "已读")
        items = [m for m in items if m["read"] == want_read]
    paged = slice_page(items, page=page, page_size=page_size)
    return ok_response({**paged, "unread": unread})


@router.post("/api/v1/messages/read-all")
async def read_all_messages(
    auth: CurrentWriteUser,
    db: DBSession,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> Response:
    raw_ids = payload.get("notification_ids")
    items = await mark_messages_read(
        db,
        actor=auth.user,
        owner_person_id=str(auth.person["id"]),
        notification_ids=raw_ids,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_response({"items": items})


@router.post("/api/v1/messages/{notification_id}/read")
async def read_single_message(
    notification_id: int,
    auth: CurrentWriteUser,
    db: DBSession,
) -> Response:
    items = await mark_messages_read(
        db,
        actor=auth.user,
        owner_person_id=str(auth.person["id"]),
        notification_ids=[str(notification_id)],
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_response({"items": items})


@router.get("/api/v1/operation-logs")
async def get_operation_logs(
    auth: CurrentUser,
    db: DBSession,
    action: str = "",
    result: str = "",
    q: str = "",
    page: int = 1,
    page_size: int = 100,
) -> Response:
    data = await query_operation_logs(
        db,
        actor=auth.user,
        owner_person_id=str(auth.person["id"]),
        action=action.strip(),
        result_filter=result.strip(),
        q=q.strip(),
        page=page,
        page_size=page_size,
    )
    return ok_response(data)
