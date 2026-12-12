"""个人中心、消息通知与操作日志路由。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response

from portal.auth.session import (
    AppSettings,
    CacheRedis,
    CurrentUser,
    CurrentWriteUser,
    DBSession,
)
from portal.core.pagination import slice_page
from portal.core.responses import current_request_id, ok_response
from portal.integrations.base import requested_days
from portal.modules.personal.schemas import ReadAllIn
from portal.modules.personal.service import (
    fetch_personal_records,
    list_user_messages,
    list_user_messages_page,
    mark_messages_read,
    personal_overview_payload,
    query_operation_logs,
    sync_user_messages,
)

router = APIRouter()


@router.get("/api/v1/personal/records")
async def personal_records(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    page: int = 1,
    page_size: int = 20,
    scope: str = "",
) -> Response:
    data = await fetch_personal_records(
        session=db,
        user=auth.user,
        scope=scope.strip(),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    paged = slice_page(data["items"], page=page, page_size=page_size)
    return ok_response(
        {
            **paged,
            "summary": data["summary"],
            "state": data["state"],
            "scope": data["scope"],
            "truncated": data["truncated"],
            "message": data["message"],
        }
    )


@router.get("/api/v1/personal/home")
async def personal_home(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    scope: str = "",
) -> Response:
    bypass = bool(getattr(request.state, "bypass_cache", False))
    records = await fetch_personal_records(
        session=db,
        user=auth.user,
        scope=scope.strip(),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass,
    )
    await sync_user_messages(
        db,
        user=auth.user,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass,
    )
    msgs = await list_user_messages(
        db,
        user_id=auth.user.id,
        owner_person_id=str(auth.person["id"]),
    )
    return ok_response(
        {
            "records": records["items"],
            "messages": msgs,
            "summary": {
                **records["summary"],
                "unread": sum(1 for m in msgs if not m["read"]),
            },
            "state": records["state"],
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
    data = await personal_overview_payload(
        session=db,
        actor=auth.user,
        days=requested_days(days),
        params=dict(request.query_params),
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_response(data)


@router.get("/api/v1/messages")
async def get_messages(
    request: Request,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    kind: str = "",
    read: str = "",
    page: int = 1,
    page_size: int = 20,
) -> Response:
    if read not in ("", "全部", "true", "false", "read", "unread", "已读", "未读"):
        raise HTTPException(400, "已读筛选不正确。")
    await sync_user_messages(
        db,
        user=auth.user,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    data = await list_user_messages_page(
        db,
        user_id=auth.user.id,
        owner_person_id=str(auth.person["id"]),
        kind=kind,
        read=read,
        page=page,
        page_size=page_size,
    )
    return ok_response(data)


@router.post("/api/v1/messages/read-all")
async def read_all_messages(
    auth: CurrentWriteUser,
    db: DBSession,
    payload: ReadAllIn | None = None,
) -> Response:
    raw_ids = payload.notification_ids if payload is not None else None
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
    scope: str = "",
    audit: str = "",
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
        scope=scope,
        audit=audit,
        action=action.strip(),
        result_filter=result.strip(),
        q=q.strip(),
        page=page,
        page_size=page_size,
    )
    return ok_response(data)
