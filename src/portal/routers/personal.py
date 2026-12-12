"""个人中心、消息通知与操作日志路由。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, Response

from portal.core.responses import current_request_id, ok_envelope
from portal.schemas.common import ApiResponse
from portal.schemas.personal import (
    MessageItemsResponse,
    MessageListResponse,
    MessageReadAllRequest,
    MessagesQuery,
    OperationLogListResponse,
    OperationLogsQuery,
    PersonalHomeQuery,
    PersonalHomeResponse,
    PersonalHomeSummaryResponse,
    PersonalOverviewQuery,
    PersonalOverviewResponse,
    PersonalRecordsQuery,
    PersonalRecordsResponse,
)
from portal.services.auth.session import (
    AppSettings,
    CacheRedis,
    CurrentUser,
    CurrentWriteUser,
    DBSession,
)
from portal.services.integrations.base import requested_days
from portal.services.personal import (
    fetch_personal_records,
    list_user_messages,
    list_user_messages_page,
    mark_messages_read,
    personal_overview_payload,
    query_operation_logs,
    sync_user_messages,
)

router = APIRouter()


@router.get("/api/v1/personal/records", response_model=ApiResponse[PersonalRecordsResponse])
async def personal_records(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[PersonalRecordsQuery, Query()],
) -> ApiResponse[PersonalRecordsResponse]:
    data = await fetch_personal_records(
        session=db,
        user=auth.user,
        scope=query.scope,
        page=query.page,
        page_size=query.page_size,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, data)


@router.get("/api/v1/personal/home", response_model=ApiResponse[PersonalHomeResponse])
async def personal_home(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[PersonalHomeQuery, Query()],
) -> ApiResponse[PersonalHomeResponse]:
    bypass = bool(getattr(request.state, "bypass_cache", False))
    records = await fetch_personal_records(
        session=db,
        user=auth.user,
        scope=query.scope,
        page=1,
        page_size=100,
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
        owner_person_id=auth.person.id,
    )
    data = PersonalHomeResponse(
        records=records.items,
        messages=msgs,
        summary=PersonalHomeSummaryResponse(
            records=records.summary.records,
            results=records.summary.results,
            unread=sum(1 for m in msgs if not m.read),
        ),
        state=records.state,
    )
    return ok_envelope(response, data)


@router.get("/api/v1/personal/overview", response_model=ApiResponse[PersonalOverviewResponse])
async def personal_overview(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[PersonalOverviewQuery, Query()],
) -> ApiResponse[PersonalOverviewResponse]:
    requested_days(query.days)
    data = await personal_overview_payload(
        session=db,
        actor=auth.user,
        query=query,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bool(getattr(request.state, "bypass_cache", False)),
    )
    return ok_envelope(response, data)


@router.get("/api/v1/messages", response_model=ApiResponse[MessageListResponse])
async def get_messages(
    request: Request,
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    settings: AppSettings,
    redis_helper: CacheRedis,
    query: Annotated[MessagesQuery, Query()],
) -> ApiResponse[MessageListResponse]:
    if query.read not in ("", "全部", "true", "false", "read", "unread", "已读", "未读"):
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
        owner_person_id=auth.person.id,
        query=query,
    )
    return ok_envelope(response, data)


@router.post("/api/v1/messages/read-all", response_model=ApiResponse[MessageItemsResponse])
async def read_all_messages(
    response: Response,
    auth: CurrentWriteUser,
    db: DBSession,
    payload: MessageReadAllRequest | None = None,
) -> ApiResponse[MessageItemsResponse]:
    raw_ids = payload.notification_ids if payload is not None else None
    result = await mark_messages_read(
        db,
        actor=auth.user,
        owner_person_id=auth.person.id,
        notification_ids=raw_ids,
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_envelope(response, result)


@router.post(
    "/api/v1/messages/{notification_id}/read",
    response_model=ApiResponse[MessageItemsResponse],
)
async def read_single_message(
    notification_id: int,
    response: Response,
    auth: CurrentWriteUser,
    db: DBSession,
) -> ApiResponse[MessageItemsResponse]:
    result = await mark_messages_read(
        db,
        actor=auth.user,
        owner_person_id=auth.person.id,
        notification_ids=[str(notification_id)],
        request_id=current_request_id(),
        client_ip=auth.client_ip,
    )
    return ok_envelope(response, result)


@router.get("/api/v1/operation-logs", response_model=ApiResponse[OperationLogListResponse])
async def get_operation_logs(
    response: Response,
    auth: CurrentUser,
    db: DBSession,
    query: Annotated[OperationLogsQuery, Query()],
) -> ApiResponse[OperationLogListResponse]:
    cleaned = OperationLogsQuery(
        scope=query.scope,
        audit=query.audit,
        action=query.action.strip(),
        result=query.result.strip(),
        q=query.q.strip(),
        page=query.page,
        page_size=query.page_size,
    )
    data = await query_operation_logs(
        db,
        actor=auth.user,
        owner_person_id=auth.person.id,
        query=cleaned,
    )
    return ok_envelope(response, data)
