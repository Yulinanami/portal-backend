"""个人消息收件箱、已读状态更新、工作台聚合与操作日志查询服务。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import structlog
from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.config import Settings
from portal.core.pagination import parse_page_args
from portal.core.redis import RedisHelper
from portal.database import CST, format_cst_date, release_readonly_session, utcnow_naive
from portal.models import AuditLog, Notification, NotificationSyncCursor, User
from portal.schemas.common import TaskRecordResponse
from portal.schemas.newapi import ModelOverviewQuery
from portal.schemas.personal import (
    MessageItemsResponse,
    MessageListResponse,
    MessageResponse,
    MessagesQuery,
    OperationLogListResponse,
    OperationLogResponse,
    OperationLogsQuery,
    PersonalOverviewQuery,
    PersonalOverviewResponse,
    PersonalOverviewServiceBlockResponse,
    PersonalRecordsResponse,
    PersonalRecordsSummaryResponse,
    PersonalResearchOverviewResponse,
    PersonalResearchSummaryResponse,
)
from portal.services.auth.service import write_audit_log
from portal.services.integrations.base import IntegrationUnavailableError
from portal.services.integrations.datahub import (
    fetch_notifications as data_notifications,
)
from portal.services.integrations.datahub import (
    fetch_tasks as data_tasks,
)
from portal.services.integrations.dify import fetch_agent_snapshot
from portal.services.integrations.newapi import fetch_model_overview
from portal.services.integrations.research import (
    fetch_notifications as research_notifications,
)
from portal.services.integrations.research import (
    fetch_tasks as research_tasks,
)

MESSAGE_KINDS: dict[str, str] = {
    "usage_request": "审批提醒",
    "publication": "申请进度",
    "task_success": "任务通知",
    "task_failure": "任务通知",
}
_MESSAGE_SYNC_TTL = 20
_MESSAGE_CHUNK = 50


def _parse_notification_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=CST)
    return moment.astimezone(UTC).replace(tzinfo=None)


async def _upsert_notifications(
    session: AsyncSession,
    *,
    user_id: int,
    system: str,
    items: list[dict[str, Any]],
) -> None:
    now = utcnow_naive()
    rows: list[dict[str, Any]] = []
    for item in items:
        event_id = str(item.get("event_id") or "").strip()[:128]
        if not event_id:
            continue
        occurred = _parse_notification_time(item.get("occurred_at")) or now
        raw_kind = str(item.get("kind") or "")
        rows.append(
            {
                "source_system": system,
                "source_event_id": event_id,
                "recipient_user_id": user_id,
                "kind": MESSAGE_KINDS.get(raw_kind, raw_kind or "任务通知")[:40],
                "title": str(item.get("title") or "")[:200],
                "description": str(item.get("description") or ""),
                "object_ref": str(item.get("object_id") or "")[:128] or None,
                "business_status": str(item.get("business_status") or "")[:32] or None,
                "detail_url": str(item.get("detail_url") or "")[:2048] or None,
                "occurred_at": occurred,
                "retracted": 1 if item.get("retracted") else 0,
                "created_at": now,
            }
        )
    if not rows:
        return

    dialect = session.get_bind().dialect.name
    for start in range(0, len(rows), _MESSAGE_CHUNK):
        chunk = rows[start : start + _MESSAGE_CHUNK]
        if dialect == "sqlite":
            stmt_sq = sqlite_insert(Notification).values(chunk)
            stmt_sq = stmt_sq.on_conflict_do_update(
                index_elements=["source_system", "source_event_id", "recipient_user_id"],
                set_={
                    "kind": stmt_sq.excluded.kind,
                    "title": stmt_sq.excluded.title,
                    "description": stmt_sq.excluded.description,
                    "object_ref": stmt_sq.excluded.object_ref,
                    "business_status": stmt_sq.excluded.business_status,
                    "detail_url": stmt_sq.excluded.detail_url,
                    "occurred_at": stmt_sq.excluded.occurred_at,
                    "retracted": stmt_sq.excluded.retracted,
                },
            )
            await session.execute(stmt_sq)
        else:
            stmt_my = mysql_insert(Notification).values(chunk)
            stmt_my = stmt_my.on_duplicate_key_update(
                kind=stmt_my.inserted.kind,
                title=stmt_my.inserted.title,
                description=stmt_my.inserted.description,
                object_ref=stmt_my.inserted.object_ref,
                business_status=stmt_my.inserted.business_status,
                detail_url=stmt_my.inserted.detail_url,
                occurred_at=stmt_my.inserted.occurred_at,
                retracted=stmt_my.inserted.retracted,
            )
            await session.execute(stmt_my)


async def _upsert_sync_cursor(
    session: AsyncSession,
    *,
    system: str,
    user_id: int,
    cursor_value: str,
) -> None:
    now = utcnow_naive()
    dialect = session.get_bind().dialect.name
    values = {
        "source_system": system,
        "user_id": user_id,
        "cursor": cursor_value[:255],
        "updated_at": now,
    }
    if dialect == "sqlite":
        stmt_sq = sqlite_insert(NotificationSyncCursor).values(**values)
        stmt_sq = stmt_sq.on_conflict_do_update(
            index_elements=["source_system", "user_id"],
            set_={"cursor": stmt_sq.excluded.cursor, "updated_at": stmt_sq.excluded.updated_at},
        )
        await session.execute(stmt_sq)
    else:
        stmt_my = mysql_insert(NotificationSyncCursor).values(**values)
        stmt_my = stmt_my.on_duplicate_key_update(
            cursor=stmt_my.inserted.cursor,
            updated_at=stmt_my.inserted.updated_at,
        )
        await session.execute(stmt_my)


async def sync_user_messages(
    session: AsyncSession,
    *,
    user: User,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> None:
    """按游标增量拉取数据加工与科研助手通知；上游不可用时跳过。"""
    if not (user.employee_no or "").strip():
        return
    if not settings.datahub_token.strip() and not settings.research_token.strip():
        return

    ttl_key = f"portal:msg_sync:ttl:{user.id}"
    lock_key = f"portal:lock:msg_sync:{user.id}"
    if not bypass_cache and await redis_helper.client.get(ttl_key):
        return

    async with redis_helper.distributed_lock(lock_key, ttl_seconds=20):
        if not bypass_cache and await redis_helper.client.get(ttl_key):
            return
        await redis_helper.client.set(ttl_key, "1", ex=_MESSAGE_SYNC_TTL)

        cursor_rows = (
            await session.execute(
                select(NotificationSyncCursor.source_system, NotificationSyncCursor.cursor).where(
                    NotificationSyncCursor.user_id == user.id
                )
            )
        ).all()
        cursor_map = {str(src): str(cur or "") for src, cur in cursor_rows}
        await release_readonly_session(session)

        fetched: list[tuple[str, dict[str, Any]]] = []
        for system, fetcher in (
            ("data", data_notifications),
            ("research", research_notifications),
        ):
            try:
                payload = await fetcher(
                    session=session,
                    user=user,
                    since=cursor_map.get(system) or None,
                    settings=settings,
                    redis_helper=redis_helper,
                )
            except IntegrationUnavailableError as exc:
                structlog.get_logger("portal.messages").warning(
                    "notifications_upstream_unavailable",
                    source=system,
                    error=str(exc),
                )
                continue
            if payload:
                fetched.append((system, payload))

        synced_any = False
        for system, payload in fetched:
            items = payload.get("items") or []
            if items:
                await _upsert_notifications(
                    session,
                    user_id=user.id,
                    system=system,
                    items=items,
                )
                synced_any = True
            next_cursor = str(payload.get("cursor") or "").strip()
            if next_cursor:
                await _upsert_sync_cursor(
                    session,
                    system=system,
                    user_id=user.id,
                    cursor_value=next_cursor,
                )
                synced_any = True
        if synced_any:
            await session.commit()


def serialize_message(row: Notification, *, owner_person_id: str) -> MessageResponse:
    platform = "assistant" if row.source_system == "research" else row.source_system
    return MessageResponse(
        id=str(row.id),
        kind=row.kind,
        title=row.title,
        description=row.description,
        platform=platform,
        object=row.object_ref or "",
        time=format_cst_date(row.occurred_at, with_time=True),
        read=row.read_at is not None,
        state=row.business_status or "",
        owner=owner_person_id,
        url=row.detail_url or "",
    )


async def list_user_messages(
    session: AsyncSession,
    *,
    user_id: int,
    owner_person_id: str,
) -> list[MessageResponse]:
    """查询用户全部有效站内消息。"""
    rows = list(
        (
            await session.scalars(
                select(Notification)
                .where(
                    Notification.recipient_user_id == user_id,
                    Notification.retracted == 0,
                )
                .order_by(Notification.occurred_at.desc(), Notification.id.desc())
            )
        ).all()
    )
    return [serialize_message(r, owner_person_id=owner_person_id) for r in rows]


async def list_user_messages_page(
    session: AsyncSession,
    *,
    user_id: int,
    owner_person_id: str,
    query: MessagesQuery,
) -> MessageListResponse:
    """分页读取个人消息：类型与已读筛选下推到 SQL，`unread` 恒为全部未读数。"""
    p, s = parse_page_args(query.page, query.page_size, default_size=20, max_size=100)
    conds: list[Any] = [
        Notification.recipient_user_id == user_id,
        Notification.retracted == 0,
    ]
    if query.kind and query.kind != "全部":
        conds.append(Notification.kind == query.kind)
    if query.read and query.read != "全部":
        want_read = query.read in ("true", "read", "已读")
        conds.append(
            Notification.read_at.is_not(None) if want_read else Notification.read_at.is_(None)
        )

    total = int(
        (await session.scalar(select(func.count(Notification.id)).where(*conds))) or 0
    )
    unread = int(
        (
            await session.scalar(
                select(func.count(Notification.id)).where(
                    Notification.recipient_user_id == user_id,
                    Notification.retracted == 0,
                    Notification.read_at.is_(None),
                )
            )
        )
        or 0
    )
    rows = (
        await session.scalars(
            select(Notification)
            .where(*conds)
            .order_by(Notification.occurred_at.desc(), Notification.id.desc())
            .offset((p - 1) * s)
            .limit(s)
        )
    ).all()
    return MessageListResponse(
        items=[serialize_message(r, owner_person_id=owner_person_id) for r in rows],
        page=p,
        page_size=s,
        total=total,
        unread=unread,
    )


async def mark_messages_read(
    session: AsyncSession,
    *,
    actor: User,
    owner_person_id: str,
    notification_ids: list[str] | None,
    request_id: str,
    client_ip: str,
) -> MessageItemsResponse:
    """批量将指定或全部未读站内消息标记为已读。"""
    now = utcnow_naive()
    if notification_ids:
        target_ids = sorted({int(x) for x in notification_ids})
        found_count = int(
            (
                await session.scalar(
                    select(func.count(Notification.id)).where(
                        Notification.id.in_(target_ids),
                        Notification.recipient_user_id == actor.id,
                        Notification.retracted == 0,
                    )
                )
            )
            or 0
        )
        if found_count != len(target_ids):
            raise HTTPException(404, "消息不存在或不可访问。")

        await session.execute(
            update(Notification)
            .where(
                Notification.id.in_(target_ids),
                Notification.recipient_user_id == actor.id,
                Notification.retracted == 0,
                Notification.read_at.is_(None),
            )
            .values(read_at=now)
        )
        audit_oid = ",".join(str(x) for x in target_ids)[:128]
        audit_count = len(target_ids)
    else:
        res = await session.execute(
            update(Notification)
            .where(
                Notification.recipient_user_id == actor.id,
                Notification.retracted == 0,
                Notification.read_at.is_(None),
            )
            .values(read_at=now)
        )
        audit_oid = "all"
        audit_count = int(cast(CursorResult[Any], res).rowcount or 0)

    await write_audit_log(
        session,
        actor_user_id=actor.id,
        actor_name=actor.name,
        action="messages.read",
        object_type="notifications",
        object_id=audit_oid,
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail={"count": audit_count},
    )
    await session.commit()
    items = await list_user_messages(
        session,
        user_id=actor.id,
        owner_person_id=owner_person_id,
    )
    return MessageItemsResponse(items=items)


async def query_operation_logs(
    session: AsyncSession,
    *,
    actor: User,
    owner_person_id: str,
    query: OperationLogsQuery,
) -> OperationLogListResponse:
    """分页查询本人操作日志或管理员全站审计日志。"""
    page, page_size = parse_page_args(
        query.page, query.page_size, default_size=100, max_size=200
    )
    if query.result and query.result not in ("success", "failed", "denied"):
        raise HTTPException(400, "结果筛选不正确。")

    is_audit = query.scope.strip() == "audit" or query.audit.strip().lower() in ("1", "true")
    conds: list[Any] = []
    if is_audit:
        if actor.role_code not in ("admin", "super_admin"):
            raise HTTPException(403, "仅管理员可以查看审计日志。")
    else:
        conds.append(AuditLog.actor_user_id == actor.id)
    if query.action:
        conds.append(AuditLog.action == query.action)
    if query.result:
        conds.append(AuditLog.result == query.result)
    if query.q:
        conds.append(
            or_(
                AuditLog.actor_name.icontains(query.q, autoescape=True),
                AuditLog.action.icontains(query.q, autoescape=True),
                AuditLog.object_id.icontains(query.q, autoescape=True),
            )
        )

    total = int((await session.scalar(select(func.count(AuditLog.id)).where(*conds))) or 0)
    rows = list(
        (
            await session.scalars(
                select(AuditLog)
                .where(*conds)
                .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
    )
    return OperationLogListResponse(
        items=[
            OperationLogResponse(
                id=str(r.id),
                time=format_cst_date(r.created_at, with_time=True),
                name=r.actor_name or "系统",
                actor=r.actor_name or "系统",
                user=r.actor_name or "系统",
                action=r.action,
                object=r.object_id,
                object_type=r.object_type,
                result=r.result,
                detail=r.detail,
                ip=r.ip or "",
                request_id=r.request_id,
                owner=owner_person_id,
            )
            for r in rows
        ],
        page=page,
        page_size=page_size,
        total=total,
    )


async def fetch_personal_records(
    *,
    session: AsyncSession,
    user: User | None,
    scope: str,
    page: int = 1,
    page_size: int = 20,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> PersonalRecordsResponse:
    """组合科研与数据两端的任务记录并分页：超管全平台，其余本人口径。"""
    cleaned_scope = scope.strip()
    if cleaned_scope not in ("", "self", "platform"):
        raise HTTPException(400, "查询范围参数不正确。")
    is_super = user is not None and user.role_code == "super_admin"
    if cleaned_scope == "platform" and not is_super:
        if user is None or user.role_code not in ("admin", "super_admin"):
            raise HTTPException(403, "仅管理员可以执行此操作。")
        raise HTTPException(
            400, "个人办理记录仅按本人口径查询（上游任务接口要求必传本人标识）。"
        )

    p, s = parse_page_args(page, page_size, default_size=20, max_size=100)
    actual_scope = "platform" if is_super else "self"
    employee_no = (user.employee_no if user is not None else None) or ""
    if not is_super and not employee_no.strip():
        return PersonalRecordsResponse(
            items=[],
            page=p,
            page_size=s,
            total=0,
            summary=PersonalRecordsSummaryResponse(records=0, results=0),
            state="missing_employee_no",
            scope="self",
            truncated=False,
            message="当前账号未绑定院工号，无法读取本人范围的办理记录。",
        )

    owner = str(user.id) if user is not None else ""
    sources = (
        (bool(settings.research_token.strip()), research_tasks),
        (bool(settings.datahub_token.strip()), data_tasks),
    )
    items: list[TaskRecordResponse] = []
    errors: list[str] = []
    truncated = False
    queried = 0
    for configured, fetcher in sources:
        if not configured:
            continue
        queried += 1
        try:
            batch_items, batch_truncated = await fetcher(
                session=session,
                user=user,
                settings=settings,
                redis_helper=redis_helper,
                owner_person_id=owner,
                bypass_cache=bypass_cache,
            )
            items.extend(batch_items)
            if batch_truncated:
                truncated = True
        except IntegrationUnavailableError as exc:
            errors.append(str(exc))

    items.sort(key=lambda record: record.updated, reverse=True)
    state = "not_connected" if queried == 0 else ("partial" if errors else "ready")
    total = len(items)
    start = (p - 1) * s
    return PersonalRecordsResponse(
        items=items[start : start + s],
        page=p,
        page_size=s,
        total=total,
        summary=PersonalRecordsSummaryResponse(
            records=total,
            results=sum(1 for record in items if record.result),
        ),
        state=state,
        scope=actual_scope,
        truncated=truncated,
        message="；".join(errors),
    )


async def _personal_research_overview(
    *,
    session: AsyncSession,
    actor: User,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool,
) -> PersonalResearchOverviewResponse:
    is_super = actor.role_code == "super_admin"
    target_scope = "platform" if is_super else "self"
    if not settings.research_token.strip():
        return PersonalResearchOverviewResponse(
            state="not_connected",
            scope=target_scope,
            records=[],
            summary=PersonalResearchSummaryResponse(records=0),
            coverage="科研助手集成令牌尚未配置，当前展示空状态。",
        )
    if not is_super and not (actor.employee_no or "").strip():
        return PersonalResearchOverviewResponse(
            state="missing_employee_no",
            scope="self",
            records=[],
            summary=PersonalResearchSummaryResponse(records=0),
            coverage="当前账号未绑定院工号，无法读取本人范围的科研记录。",
        )
    try:
        items, res_truncated = await research_tasks(
            session=session,
            user=actor,
            settings=settings,
            redis_helper=redis_helper,
            owner_person_id=str(actor.id),
            bypass_cache=bypass_cache,
        )
    except IntegrationUnavailableError as exc:
        return PersonalResearchOverviewResponse(
            state="not_connected",
            scope=target_scope,
            records=[],
            summary=PersonalResearchSummaryResponse(records=0),
            truncated=False,
            coverage=f"科研助手暂未连通：{exc}",
        )
    return PersonalResearchOverviewResponse(
        state="ready" if items else "empty",
        scope=target_scope,
        records=items,
        truncated=res_truncated,
        summary=PersonalResearchSummaryResponse(
            records=len(items),
            results=sum(1 for record in items if record.result),
        ),
        coverage=("全平台任务记录，不含算力任务" if is_super else "本人任务记录，不含算力任务"),
    )


async def personal_overview_payload(
    *,
    session: AsyncSession,
    actor: User,
    query: PersonalOverviewQuery,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> PersonalOverviewResponse:
    """聚合并返回个人总览跨平台数据。"""
    newapi_scope = "platform" if actor.role_code == "super_admin" else "self"
    try:
        model_res, model_meta = await fetch_model_overview(
            session=session,
            user=actor,
            query=ModelOverviewQuery(
                days=query.days,
                from_date=query.from_date,
                to=query.to,
                model_id=query.model_id,
                model=query.model,
            ),
            settings=settings,
            redis_helper=redis_helper,
            bypass_cache=bypass_cache,
        )
        newapi_dict = {
            **model_res.model_dump(by_alias=True),
            "state": str(model_meta.get("state", "ready")),
            "scope": newapi_scope,
            "message": model_res.message or "",
        }
        newapi_block = PersonalOverviewServiceBlockResponse.model_validate(newapi_dict)
    except HTTPException as exc:
        newapi_block = PersonalOverviewServiceBlockResponse(
            state="forbidden" if exc.status_code in (401, 403) else "failed",
            scope=newapi_scope,
            message=str(exc.detail),
        )

    try:
        dify_res, dify_meta = await fetch_agent_snapshot(
            session=session,
            settings=settings,
            redis_helper=redis_helper,
            bypass_cache=bypass_cache,
        )
        dify_dict = {
            **dify_res.model_dump(),
            "state": str(dify_meta.get("state", "ready")),
            "scope": "authorized",
            "message": "",
        }
        dify_block = PersonalOverviewServiceBlockResponse.model_validate(dify_dict)
    except HTTPException as exc:
        dify_block = PersonalOverviewServiceBlockResponse(
            state="forbidden" if exc.status_code in (401, 403) else "failed",
            scope="authorized",
            message=str(exc.detail),
        )

    research_data = await _personal_research_overview(
        session=session,
        actor=actor,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass_cache,
    )
    return PersonalOverviewResponse(
        newapi=newapi_block,
        research=research_data,
        dify=dify_block,
        records=research_data.records,
        actual_scope="platform" if actor.role_code == "super_admin" else "self",
    )
