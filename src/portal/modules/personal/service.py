"""个人消息收件箱、已读状态更新、工作台聚合与操作日志查询。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, cast

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from portal.auth.service import write_audit_log
from portal.core.config import Settings
from portal.core.db import format_cst_date, utcnow_naive
from portal.core.pagination import parse_page_args
from portal.core.redis import RedisHelper
from portal.db.models import AuditLog, Notification, User
from portal.integrations.base import (
    IntegrationUnavailableError,
    needs_employee_no,
    resolve_integration_scope,
)
from portal.integrations.datahub.service import fetch_tasks as data_tasks
from portal.integrations.research.service import fetch_tasks as research_tasks

# Step 5 注册的实时上游概览回调类型（解耦个人中心与外部适配层循环依赖）。
OverviewFetcher = Callable[..., Awaitable[dict[str, Any]]]
_model_overview_hook: OverviewFetcher | None = None
_agent_snapshot_hook: OverviewFetcher | None = None


def register_personal_overview_hooks(
    *,
    model_overview: OverviewFetcher | None = None,
    agent_snapshot: OverviewFetcher | None = None,
) -> None:
    global _model_overview_hook, _agent_snapshot_hook
    if model_overview is not None:
        _model_overview_hook = model_overview
    if agent_snapshot is not None:
        _agent_snapshot_hook = agent_snapshot


def serialize_message(row: Notification, *, owner_person_id: str) -> dict[str, Any]:
    platform = "assistant" if row.source_system == "research" else row.source_system
    return {
        "id": str(row.id),
        "kind": row.kind,
        "title": row.title,
        "description": row.description,
        "platform": platform,
        "object": row.object_ref or "",
        "time": format_cst_date(row.occurred_at, with_time=True),
        "read": row.read_at is not None,
        "state": row.business_status or "",
        "owner": owner_person_id,
    }


async def list_user_messages(
    session: AsyncSession,
    *,
    user_id: int,
    owner_person_id: str,
) -> list[dict[str, Any]]:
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
    kind: str = "",
    read: str = "",
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """分页读取个人消息：类型与已读筛选下推到 SQL，`unread` 恒为全部未读数。"""
    p, s = parse_page_args(page, page_size, default_size=20, max_size=100)
    conds: list[Any] = [
        Notification.recipient_user_id == user_id,
        Notification.retracted == 0,
    ]
    if kind and kind != "全部":
        conds.append(Notification.kind == kind)
    if read and read != "全部":
        want_read = read in ("true", "read", "已读")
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
    return {
        "items": [serialize_message(r, owner_person_id=owner_person_id) for r in rows],
        "page": p,
        "page_size": s,
        "total": total,
        "unread": unread,
    }


async def mark_messages_read(
    session: AsyncSession,
    *,
    actor: User,
    owner_person_id: str,
    notification_ids: list[str] | None,
    request_id: str,
    client_ip: str,
) -> list[dict[str, Any]]:
    now = utcnow_naive()
    if notification_ids is not None:
        if len(notification_ids) > 1000 or not all(
            isinstance(item, str) and item.isdecimal() for item in notification_ids
        ):
            raise HTTPException(422, "消息 ID 格式不正确。")

    target_ids: list[int] | None = None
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
        # 传空列表或全量标记时，按当前接收人全部未读直接批量置已读（修复 F20）。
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
    return await list_user_messages(
        session,
        user_id=actor.id,
        owner_person_id=owner_person_id,
    )


async def query_operation_logs(
    session: AsyncSession,
    *,
    actor: User,
    owner_person_id: str,
    action: str = "",
    result_filter: str = "",
    q: str = "",
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    if page < 1 or not (1 <= page_size <= 200):
        raise HTTPException(400, "分页参数超出范围。")
    if result_filter and result_filter not in ("success", "failed", "denied"):
        raise HTTPException(400, "结果筛选不正确。")

    # 已与用户确认：严格沿用原后端仅 super_admin 查全站，其余角色查本人。
    conds: list[Any] = []
    if actor.role_code != "super_admin":
        conds.append(AuditLog.actor_user_id == actor.id)
    if action:
        conds.append(AuditLog.action == action)
    if result_filter:
        conds.append(AuditLog.result == result_filter)
    if q:
        like = f"%{q}%"
        conds.append(
            or_(
                AuditLog.actor_name.ilike(like),
                AuditLog.action.ilike(like),
                AuditLog.object_id.ilike(like),
            )
        )

    total = int(
        (await session.scalar(select(func.count(AuditLog.id)).where(*conds))) or 0
    )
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
    return {
        "items": [
            {
                "id": str(r.id),
                "time": format_cst_date(r.created_at, with_time=True),
                "name": r.actor_name or "系统",
                "actor": r.actor_name or "系统",
                "user": r.actor_name or "系统",
                "action": r.action,
                "object": r.object_id,
                "object_type": r.object_type,
                "result": r.result,
                "detail": r.detail,
                "ip": r.ip or "",
                "request_id": r.request_id,
                "owner": owner_person_id,
            }
            for r in rows
        ],
        "page": page,
        "page_size": page_size,
        "total": total,
    }


async def fetch_personal_records(
    *,
    session: AsyncSession,
    user: User | None,
    scope: str,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    """组合科研与数据两端的任务记录（协议细节由各集成包负责）。"""
    resolved_scope = resolve_integration_scope(user, scope)
    employee_no = user.employee_no if user is not None else None
    if needs_employee_no(scope=resolved_scope, employee_no=employee_no):
        return {
            "items": [],
            "summary": {"records": 0, "results": 0},
            "state": "missing_employee_no",
            "scope": "self",
            "truncated": False,
            "message": "当前账号未绑定院工号，无法读取本人范围的办理记录。",
        }

    owner = str(user.id) if user is not None else ""
    sources = (
        (bool(settings.research_token.strip()), research_tasks),
        (bool(settings.datahub_token.strip()), data_tasks),
    )
    items: list[dict[str, Any]] = []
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
                scope=resolved_scope,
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

    items.sort(key=lambda record: record["updated"], reverse=True)
    state = "not_connected" if queried == 0 else ("partial" if errors else "ready")
    return {
        "items": items,
        "summary": {
            "records": len(items),
            "results": sum(1 for record in items if record["result"]),
        },
        "state": state,
        "scope": "platform" if resolved_scope == "platform" else "self",
        "truncated": truncated,
        "message": "；".join(errors),
    }


async def _personal_research_overview(
    *,
    session: AsyncSession,
    actor: User,
    effective_scope: str,
    res_scope: str,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool,
) -> dict[str, Any]:
    if not settings.research_token.strip():
        return {
            "state": "not_connected",
            "scope": res_scope,
            "records": [],
            "summary": {"records": 0},
            "coverage": "科研助手集成令牌尚未配置，当前展示空状态。",
        }
    if needs_employee_no(scope=effective_scope, employee_no=actor.employee_no):
        return {
            "state": "missing_employee_no",
            "scope": res_scope,
            "records": [],
            "summary": {"records": 0},
            "coverage": "当前账号未绑定院工号，无法读取本人范围的科研记录。",
        }
    try:
        items, res_truncated = await research_tasks(
            session=session,
            user=actor,
            scope=effective_scope,
            settings=settings,
            redis_helper=redis_helper,
            owner_person_id=str(actor.id),
            bypass_cache=bypass_cache,
        )
    except IntegrationUnavailableError as exc:
        return {
            "state": "not_connected",
            "scope": res_scope,
            "records": [],
            "summary": {"records": 0},
            "truncated": False,
            "coverage": f"科研助手暂未连通：{exc}",
        }
    return {
        "state": "ready" if items else "empty",
        "scope": res_scope,
        "records": items,
        "truncated": res_truncated,
        "summary": {
            "records": len(items),
            "results": sum(1 for record in items if record["result"]),
        },
        "coverage": "数据来自科研助手实时集成记录。",
    }


async def personal_overview_payload(
    *,
    session: AsyncSession,
    actor: User,
    days: int,
    params: dict[str, Any],
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    effective_scope = resolve_integration_scope(actor, "")
    res_scope = "platform" if effective_scope == "platform" else "self"
    newapi_data: dict[str, Any] = {
        "state": "not_connected",
        "scope": res_scope,
        "message": "模型服务适配器尚未挂载或未绑定令牌。",
    }
    dify_data: dict[str, Any] = {
        "state": "not_connected",
        "scope": "self",
        "message": "智能体平台适配器尚未挂载。",
    }

    if _model_overview_hook is not None:
        try:
            newapi_res = await _model_overview_hook(
                session=session,
                user=actor,
                days=days,
                params=params,
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
            )
            newapi_data = {
                **newapi_res,
                "state": (newapi_res.get("_meta") or {}).get("state", "ready"),
                "scope": res_scope,
                "message": newapi_res.get("message", ""),
            }
        except HTTPException as exc:
            newapi_data = {
                "state": "forbidden" if exc.status_code in (401, 403) else "failed",
                "scope": res_scope,
                "message": str(exc.detail),
            }

    if _agent_snapshot_hook is not None:
        try:
            dify_res = await _agent_snapshot_hook(
                session=session,
                user=actor,
                params=params,
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
            )
            dify_data = {
                **dify_res,
                "state": (dify_res.get("_meta") or {}).get("state", "ready"),
                "scope": "self",
                "message": dify_res.get("message", ""),
            }
        except HTTPException as exc:
            dify_data = {
                "state": "forbidden" if exc.status_code in (401, 403) else "failed",
                "scope": "self",
                "message": str(exc.detail),
            }

    research_data = await _personal_research_overview(
        session=session,
        actor=actor,
        effective_scope=effective_scope,
        res_scope=res_scope,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass_cache,
    )
    return {
        "newapi": newapi_data,
        "research": research_data,
        "dify": dify_data,
        "records": research_data["records"],
        "actual_scope": res_scope,
    }
