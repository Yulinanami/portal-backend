"""数据加工统计、数据集目录与任务记录适配（`/integration/v1/data/*`）。"""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from portal.auth.sso_platforms import resolve_runtime_endpoints
from portal.core.config import Settings
from portal.core.db import cst_today_str, release_readonly_session
from portal.core.pagination import slice_page
from portal.core.redis import RedisHelper
from portal.db.models import User
from portal.integrations.base import (
    IntegrationUnavailableError,
    cst_date_window,
    fetch_integration_json,
    fetch_integration_pages,
    format_upstream_minute,
    needs_employee_no,
    resolve_integration_scope,
    scope_label,
    scope_query,
    task_state,
    upstream_day,
)

SYSTEM = "data"
BASE_PATH = "/integration/v1/data"

DATA_TYPES = {
    "image": "图像",
    "text": "文本",
    "qa": "问答对",
    "table": "结构化表格",
}
ACCESS_LABELS = {
    "approval": "需源平台审批",
    "open": "开放下载",
    "public": "公开",
    "internal": "院内可见",
}
EVENT_KINDS = {
    "dataset_update": "目录更新",
    "task_update": "加工动态",
}
TASK_KINDS = {
    "parse": "文档解析",
    "annotation": "数据标注",
    "generation": "数据生成",
    "clean": "数据清洗",
}
def _empty_statistics_payload(
    message: str,
    *,
    state: str = "not_connected",
    missing_field: str = "datahub_token",
    scope: str = "authorized",
) -> dict[str, Any]:
    """未配置令牌或缺少工号时的标准空态，`as_of` 始终为有效东八区日期。"""
    today = cst_today_str()
    return {
        "current": None,
        "daily": [],
        "events": [],
        "as_of": today,
        "state": state,
        "data_source": "not_connected",
        "coverage_from": None,
        "message": message,
        "frontend": {
            "snapshots": [],
            "activities": [],
            "type_distribution": {},
            "top_by_files": [],
            "storage_bytes": None,
            "coverage_from": None,
        },
        "notes": [],
        "_meta": {
            "data_origin": "portal",
            "storage": "none",
            "scope": scope,
            "state": state,
            "sources": ["datahub"],
            "missing_fields": [missing_field],
            "as_of": today,
        },
    }


async def fetch_statistics(
    *,
    session: AsyncSession,
    user: User | None,
    scope: str,
    days: int,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    """数据加工统计：日汇总与加工动态并行读取，按范围参数区分平台/本人。"""
    resolved_scope = resolve_integration_scope(user, scope)
    resolved_label = scope_label(resolved_scope)
    endpoints = await resolve_runtime_endpoints(session, settings)
    await release_readonly_session(session)
    base = endpoints.get("data") or settings.effective_datahub_base
    token = settings.datahub_token.strip()
    if not token:
        return _empty_statistics_payload(
            "数据加工平台集成令牌尚未配置，当前展示空状态。", scope=resolved_label
        )
    employee_no = user.employee_no if user is not None else None
    if needs_employee_no(scope=resolved_scope, employee_no=employee_no):
        return _empty_statistics_payload(
            "当前账号未绑定院工号，无法读取本人范围的数据加工统计。",
            state="missing_employee_no",
            missing_field="employee_no",
            scope=resolved_label,
        )

    scope_params = scope_query(scope=resolved_scope, employee_no=employee_no)
    start_str, end_str, _ = cst_date_window(days)
    try:
        stats_res, acts_res = await asyncio.gather(
            fetch_integration_json(
                system=SYSTEM,
                base_url=base,
                token=token,
                path=f"{BASE_PATH}/statistics",
                params={**(scope_params or {}), "from": start_str, "to": end_str},
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
            ),
            fetch_integration_pages(
                system=SYSTEM,
                base_url=base,
                token=token,
                path=f"{BASE_PATH}/activities",
                params=scope_params,
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
                page_size=500,
                max_pages=4,
            ),
        )
    except IntegrationUnavailableError as exc:
        return _empty_statistics_payload(
            f"数据加工平台暂未连通：{exc}",
            missing_field="datahub_unavailable",
            scope=resolved_label,
        )

    meta = stats_res.get("meta") or {}
    coverage = upstream_day(meta.get("coverage_from"))
    ordered_daily = sorted(
        (r for r in (stats_res.get("daily") or []) if isinstance(r, dict)),
        key=lambda r: str(r.get("date") or ""),
    )
    if days:
        ordered_daily = ordered_daily[-days:]
    daily_fields = (
        ("datasets", "datasets"),
        ("files", "files"),
        ("pending", "pending"),
        ("annotation", "annotation"),
        ("generation", "generation"),
        ("standard", "standardized_datasets"),
    )
    daily: list[dict[str, Any]] = []
    for row in ordered_daily:
        day = upstream_day(row.get("date"))
        covered = not coverage or not day or day >= coverage
        point: dict[str, Any] = {"date": row.get("date")}
        for key, src_key in daily_fields:
            point[key] = int(row.get(src_key) or 0) if covered else None
        daily.append(point)
    current = next((row for row in reversed(daily) if row["files"] is not None), None)

    events = [
        {
            "date": upstream_day(row.get("occurred_at")),
            "kind": EVENT_KINDS.get(str(row.get("kind") or ""), str(row.get("kind") or "加工动态")),
            "text": row.get("title") or "",
            "detail": row.get("summary") or "",
            "url": row.get("object_url") or "",
        }
        for row in (acts_res.get("items") or [])
        if isinstance(row, dict)
    ]

    as_of = upstream_day(meta.get("as_of")) or cst_today_str()
    missing_fields = ["activities_truncated"] if acts_res.get("truncated") else []
    raw_storage = stats_res.get("storage_bytes")
    storage_bytes = (
        int(raw_storage) if isinstance(raw_storage, (int, float)) and raw_storage >= 0 else None
    )
    return {
        "current": current,
        "daily": daily,
        "events": events,
        "storage_bytes": storage_bytes,
        "coverage_from": coverage or None,
        "as_of": as_of,
        "state": "ready",
        "data_source": "integration",
        "frontend": {
            "snapshots": daily,
            "activities": events,
            "type_distribution": stats_res.get("type_distribution") or {},
            "top_by_files": stats_res.get("top_by_files") or [],
            "storage_bytes": storage_bytes,
            "coverage_from": coverage or None,
        },
        "notes": meta.get("notes") or [],
        "_meta": {
            "data_origin": "api",
            "storage": "upstream",
            "scope": resolved_label,
            "state": "partial" if missing_fields else "ready",
            "sources": ["datahub"],
            "missing_fields": missing_fields,
            "as_of": as_of,
        },
    }


async def fetch_catalog(
    *,
    session: AsyncSession,
    user: User | None,
    params: dict[str, Any],
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    """数据集目录：按权限与范围拉取上游分页并在门户侧筛选分页。"""
    resolved_scope = resolve_integration_scope(user, str(params.get("scope") or ""))
    endpoints = await resolve_runtime_endpoints(session, settings)
    await release_readonly_session(session)
    base = endpoints.get("data") or settings.effective_datahub_base
    token = settings.datahub_token.strip()
    page = params.get("page", 1)
    page_size = params.get("page_size", 20)
    if not token:
        paged = slice_page([], page=page, page_size=page_size)
        paged["state"] = "not_connected"
        paged["message"] = "数据加工平台集成令牌尚未配置，当前无数据集记录。"
        return paged

    employee_no = user.employee_no if user is not None else None
    if needs_employee_no(scope=resolved_scope, employee_no=employee_no):
        paged = slice_page([], page=page, page_size=page_size)
        paged["state"] = "missing_employee_no"
        paged["message"] = "当前账号未绑定院工号，无法读取本人范围的数据集目录。"
        return paged

    query = dict(scope_query(scope=resolved_scope, employee_no=employee_no) or {})
    if resolved_scope != "platform":
        query["status"] = "published"
    try:
        res = await fetch_integration_pages(
            system=SYSTEM,
            base_url=base,
            token=token,
            path=f"{BASE_PATH}/datasets",
            params=query,
            settings=settings,
            redis_helper=redis_helper,
            bypass_cache=bypass_cache,
            max_pages=20,
        )
    except IntegrationUnavailableError as exc:
        paged = slice_page([], page=page, page_size=page_size)
        paged["state"] = "not_connected"
        paged["message"] = f"数据加工平台暂未连通：{exc}"
        return paged

    items: list[dict[str, Any]] = []
    for row in res.get("items") or []:
        if not isinstance(row, dict):
            continue
        mode = str(row.get("access_mode") or "")
        items.append(
            {
                "id": str(row.get("dataset_id") or ""),
                "name": row.get("name") or "",
                "type": DATA_TYPES.get(str(row.get("type") or ""), row.get("type") or "未分类"),
                "topic": row.get("topic") or "",
                "description": row.get("description") or "",
                "files": int(row.get("file_count") or 0),
                "pending": int(row.get("pending_file_count") or 0),
                "rows": int(row.get("record_count") or 0),
                "standard": bool(row.get("standardized")),
                "version": row.get("version") or "—",
                "updated": upstream_day(row.get("updated_at")),
                "source": "数据知识加工平台",
                "access": ACCESS_LABELS.get(mode, "需源平台授权"),
                "status": row.get("status") or "",
                "url": row.get("detail_url"),
                "apply_url": row.get("apply_url"),
            }
        )

    keyword = str(params.get("q") or "").strip().casefold()
    category = str(params.get("type") or "")
    filtered = [
        item
        for item in items
        if (not category or category == "全部" or item["type"] == category)
        and (
            not keyword
            or keyword
            in (str(item["name"]) + str(item["topic"]) + str(item["description"])).casefold()
        )
    ]
    paged = slice_page(filtered, page=page, page_size=page_size)
    truncated = bool(res.get("truncated"))
    paged["truncated"] = truncated
    if truncated and not keyword and (not category or category == "全部"):
        paged["total"] = res.get("total", paged["total"])
    return paged


async def fetch_tasks(
    *,
    session: AsyncSession,
    user: User | None,
    settings: Settings,
    redis_helper: RedisHelper,
    owner_person_id: str,
    bypass_cache: bool = False,
    max_pages: int = 3,
) -> tuple[list[dict[str, Any]], bool]:
    """读取数据加工任务：超级管理员读平台全量，其他角色按本人工号读取。"""
    token = settings.datahub_token.strip()
    is_super = user is not None and user.role_code == "super_admin"
    emp = ((user.employee_no if user is not None else None) or "").strip()
    if not token or (not is_super and not emp):
        return [], False
    endpoints = await resolve_runtime_endpoints(session, settings)
    await release_readonly_session(session)
    base = endpoints.get("data") or settings.effective_datahub_base
    task_params: dict[str, Any] = (
        {"scope": "platform"} if is_super else {"scope": "self", "user": emp}
    )
    res = await fetch_integration_pages(
        system=SYSTEM,
        base_url=base,
        token=token,
        path=f"{BASE_PATH}/tasks",
        params=task_params,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass_cache,
        max_pages=max_pages,
    )

    records: list[dict[str, Any]] = []
    for row in res.get("items") or []:
        if not isinstance(row, dict):
            continue
        task_id = str(row.get("task_id") or "").strip()
        if not task_id:
            continue
        task_type = str(row.get("type") or "")
        completed = row.get("first_succeeded_at") or row.get("first_completed_at")
        records.append(
            {
                "id": task_id,
                "name": row.get("title") or "",
                "platform": "data",
                "kind": TASK_KINDS.get(task_type, task_type or "其他"),
                "state": task_state(completed_at=completed, status=str(row.get("status") or "")),
                "updated": format_upstream_minute(row.get("updated_at") or completed),
                "result": bool(row.get("has_result")),
                "units": int(row.get("processed_items") or 0),
                "owner": owner_person_id,
                "url": row.get("detail_url"),
            }
        )
    return records, bool(res.get("truncated"))


NOTIFY_LIMIT = 500
NOTIFY_MAX = 2000


async def fetch_notifications(
    *,
    session: AsyncSession,
    user: User,
    since: str | None,
    settings: Settings,
    redis_helper: RedisHelper,
) -> dict[str, Any] | None:
    """按游标增量拉取本人数据加工真实通知；未配置令牌或无工号返回 None。"""
    token = settings.datahub_token.strip()
    emp = (user.employee_no or "").strip()
    if not token or not emp:
        return None
    endpoints = await resolve_runtime_endpoints(session, settings)
    await release_readonly_session(session)
    base = endpoints.get("data") or settings.effective_datahub_base

    items: list[dict[str, Any]] = []
    cursor: str | None = None
    last_sync_cursor = ""
    while True:
        params: dict[str, Any] = {"scope": "authorized", "user": emp, "limit": NOTIFY_LIMIT}
        if since:
            params["since"] = since
        if cursor:
            params["cursor"] = cursor
        data = await fetch_integration_json(
            system=SYSTEM,
            base_url=base,
            token=token,
            path="/integration/v1/notifications",
            params=params,
            settings=settings,
            redis_helper=redis_helper,
            bypass_cache=True,
        )
        batch = [r for r in (data.get("items") or []) if isinstance(r, dict)]
        items.extend(batch)
        if data.get("sync_cursor"):
            last_sync_cursor = str(data.get("sync_cursor"))
        next_cursor = data.get("next_cursor")
        if not next_cursor or not batch or len(items) >= NOTIFY_MAX:
            break
        cursor = str(next_cursor)
    return {"items": items[:NOTIFY_MAX], "cursor": last_sync_cursor}
