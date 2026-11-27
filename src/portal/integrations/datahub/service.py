"""数据加工统计、数据集目录与任务记录适配（`/integration/v1/data/*`）。"""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from portal.auth.sso_platforms import resolve_runtime_endpoints
from portal.core.config import Settings
from portal.core.db import cst_today_str
from portal.core.pagination import slice_page
from portal.core.redis import RedisHelper
from portal.db.models import User
from portal.integrations.base import (
    IntegrationUnavailableError,
    cst_now_iso,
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
        "message": message,
        "frontend": {
            "snapshots": [],
            "activities": [],
            "type_distribution": {},
            "top_by_files": [],
            "storage_bytes": None,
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
    try:
        stats_res, acts_res = await asyncio.gather(
            fetch_integration_json(
                system=SYSTEM,
                base_url=base,
                token=token,
                path=f"{BASE_PATH}/statistics",
                params=dict(scope_params or {}),
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
            ),
            fetch_integration_json(
                system=SYSTEM,
                base_url=base,
                token=token,
                path=f"{BASE_PATH}/activities",
                params={**(scope_params or {}), "limit": 50},
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
            ),
        )
    except IntegrationUnavailableError as exc:
        return _empty_statistics_payload(
            f"数据加工平台暂未连通：{exc}",
            missing_field="datahub_unavailable",
            scope=resolved_label,
        )

    daily = [
        {
            "date": row.get("date"),
            "datasets": int(row.get("datasets") or 0),
            "files": int(row.get("files") or 0),
            "pending": int(row.get("pending") or 0),
            "annotation": int(row.get("annotation") or 0),
            "generation": int(row.get("generation") or 0),
            "standard": int(row.get("standardized_datasets") or 0),
        }
        for row in (stats_res.get("daily") or [])
        if isinstance(row, dict)
    ]
    if days:
        daily = daily[-days:]

    events = [
        {
            "date": upstream_day(row.get("occurred_at")),
            "kind": EVENT_KINDS.get(str(row.get("kind") or ""), str(row.get("kind") or "加工动态")),
            "text": row.get("title") or "",
            "detail": row.get("summary") or "",
        }
        for row in (acts_res.get("items") or [])
        if isinstance(row, dict)
    ]

    meta = stats_res.get("meta") or {}
    as_of = upstream_day(meta.get("as_of")) or cst_now_iso()[:10]
    return {
        "current": daily[-1] if daily else None,
        "daily": daily,
        "events": events,
        "as_of": as_of,
        "state": "ready",
        "data_source": "integration",
        "frontend": {
            "snapshots": daily,
            "activities": events,
            "type_distribution": stats_res.get("type_distribution") or {},
            "top_by_files": stats_res.get("top_by_files") or [],
            "storage_bytes": stats_res.get("storage_bytes"),
        },
        "notes": meta.get("notes") or [],
        "_meta": {
            "data_origin": "api",
            "storage": "upstream",
            "scope": resolved_label,
            "state": "ready",
            "sources": ["datahub"],
            "missing_fields": [],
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

    query = scope_query(scope=resolved_scope, employee_no=employee_no)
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
    scope: str,
    settings: Settings,
    redis_helper: RedisHelper,
    owner_person_id: str,
    bypass_cache: bool = False,
    max_pages: int = 3,
) -> tuple[list[dict[str, Any]], bool]:
    """读取数据加工任务（按游标续页），返回 `(records, truncated)`；未配置令牌返回空列表。"""
    resolved_scope = resolve_integration_scope(user, scope)
    token = settings.datahub_token.strip()
    if not token:
        return [], False
    endpoints = await resolve_runtime_endpoints(session, settings)
    base = endpoints.get("data") or settings.effective_datahub_base
    scope_params = scope_query(
        scope=resolved_scope,
        employee_no=user.employee_no if user is not None else None,
    )
    res = await fetch_integration_pages(
        system=SYSTEM,
        base_url=base,
        token=token,
        path=f"{BASE_PATH}/tasks",
        params=scope_params,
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
        row_owner = (
            str(row.get("user") or row.get("owner") or "")
            if resolved_scope == "platform"
            else owner_person_id
        )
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
                "owner": row_owner,
            }
        )
    return records, bool(res.get("truncated"))
