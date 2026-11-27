"""科研助手概览与任务记录适配（`/integration/v1/research/*`）。"""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from portal.auth.sso_platforms import resolve_runtime_endpoints
from portal.core.config import Settings
from portal.core.constants import RESEARCH_CAPABILITIES
from portal.core.db import cst_today_str
from portal.core.redis import RedisHelper
from portal.db.models import User
from portal.integrations.base import (
    IntegrationUnavailableError,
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

SYSTEM = "assistant"
BASE_PATH = "/integration/v1/research"

CAPABILITY_NAMES = {
    "chart": "图表解析",
    "methods": "方法学撰写",
    "summary": "文献摘要",
    "polish": "语言润色",
    "plans": "实验方案",
    "analysis": "论文知识库",
}
SOURCE_LABELS = {
    "pdf": "PDF导入",
    "endnote": "EndNote导入",
    "zotero": "Zotero导入",
    "configured_source": "配置源",
    "unclassified": "未分类",
}
def _empty_payload(
    message: str,
    *,
    state: str = "not_connected",
    missing_field: str = "research_token",
    scope: str = "authorized",
) -> dict[str, Any]:
    """未配置令牌或缺少工号时的标准空态，`as_of` 始终为有效东八区日期。"""
    today = cst_today_str()
    return {
        "overview": {"literature": 0, "compiled": 0, "knowledge_pages": 0, "pending": 0},
        "literature_daily": [],
        "source_distribution": {},
        "recent_literature": [],
        "capability_statistics": [],
        "capabilities": list(RESEARCH_CAPABILITIES),
        "frontend": {
            "research_papers": [],
            "knowledge_pages": [],
            "research_snapshots": [],
            "research_usage": [],
            "research_efficiency": [
                {"name": name, "total": 0, "month": 0, "unit": ""}
                for name in CAPABILITY_NAMES.values()
            ],
            "research_team_rankings": [],
        },
        "as_of": today,
        "state": state,
        "data_source": "not_connected",
        "message": message,
        "_meta": {
            "data_origin": "portal",
            "storage": "none",
            "scope": scope,
            "state": state,
            "sources": ["research"],
            "missing_fields": [missing_field],
            "as_of": today,
        },
    }


async def fetch_overview(
    *,
    session: AsyncSession,
    user: User | None,
    scope: str,
    days: int,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    """科研助手概览：文献统计与文献列表并行读取，按范围参数区分平台/本人。"""
    resolved_scope = resolve_integration_scope(user, scope)
    resolved_label = scope_label(resolved_scope)
    endpoints = await resolve_runtime_endpoints(session, settings)
    base = endpoints.get("research") or settings.research_base
    token = settings.research_token.strip()
    if not token:
        return _empty_payload("科研助手集成令牌尚未配置，当前展示空状态。", scope=resolved_label)
    employee_no = user.employee_no if user is not None else None
    if needs_employee_no(scope=resolved_scope, employee_no=employee_no):
        return _empty_payload(
            "当前账号未绑定院工号，无法读取本人范围的科研数据。",
            state="missing_employee_no",
            missing_field="employee_no",
            scope=resolved_label,
        )

    scope_params = scope_query(scope=resolved_scope, employee_no=employee_no)
    try:
        stats, listing = await asyncio.gather(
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
                path=f"{BASE_PATH}/literature",
                params={**(scope_params or {}), "limit": 100},
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
            ),
        )
    except IntegrationUnavailableError as exc:
        return _empty_payload(f"科研助手暂未连通：{exc}", scope=resolved_label)

    daily_rows = stats.get("daily") or []
    snapshots = [
        {
            "date": row.get("date"),
            "added": int(row.get("added") or 0),
            "compiled": int(row.get("compiled") or 0),
        }
        for row in daily_rows
        if isinstance(row, dict)
    ]
    if days:
        snapshots = snapshots[-days:]

    usage: list[dict[str, Any]] = []
    for row in (daily_rows[-days:] if days else daily_rows):
        if not isinstance(row, dict):
            continue
        completed = row.get("completed_tasks") or {}
        for code in CAPABILITY_NAMES:
            usage.append(
                {
                    "date": row.get("date"),
                    "capability": code,
                    "completed": int(completed.get(code) or 0),
                }
            )

    totals = stats.get("processed_totals") or {}
    efficiency = [
        {
            "name": name,
            "total": int((totals.get(code) or {}).get("total") or 0),
            "month": int((totals.get(code) or {}).get("month") or 0),
            "unit": (totals.get(code) or {}).get("unit") or "",
        }
        for code, name in CAPABILITY_NAMES.items()
    ]

    papers: list[dict[str, Any]] = []
    for row in listing.get("items") or []:
        if not isinstance(row, dict):
            continue
        papers.append(
            {
                "id": row.get("literature_id") or "",
                "name": row.get("title") or "",
                "source": row.get("source_label")
                or SOURCE_LABELS.get(str(row.get("source_channel") or ""), ""),
                "created": upstream_day(row.get("imported_at")),
                "compiled": upstream_day(row.get("first_compiled_at")) or None,
                "updated": upstream_day(row.get("updated_at")),
                "state": "已编译" if row.get("compile_status") == "compiled" else "待处理",
            }
        )

    source_dist = {
        SOURCE_LABELS.get(str(key), str(key)): int(value or 0)
        for key, value in (stats.get("source_distribution") or {}).items()
    }
    overview = stats.get("overview") or {}
    as_of = upstream_day((stats.get("meta") or {}).get("as_of")) or cst_today_str()
    return {
        "overview": {
            "literature": int(overview.get("literature") or 0),
            "compiled": int(overview.get("compiled") or 0),
            "knowledge_pages": int(overview.get("knowledge_pages") or 0),
            "pending": int(overview.get("pending") or 0),
        },
        "literature_daily": snapshots,
        "source_distribution": source_dist,
        "recent_literature": sorted(papers, key=lambda p: p["updated"], reverse=True)[:6],
        "capability_statistics": usage,
        "capabilities": list(RESEARCH_CAPABILITIES),
        "frontend": {
            "research_papers": papers,
            "knowledge_pages": [],
            "research_snapshots": snapshots,
            "research_usage": usage,
            "research_efficiency": efficiency,
            "research_team_rankings": [],
        },
        "as_of": as_of,
        "state": "ready",
        "data_source": "integration",
        "_meta": {
            "data_origin": "api",
            "storage": "upstream",
            "scope": resolved_label,
            "state": "ready",
            "sources": ["research"],
            "missing_fields": [],
            "as_of": as_of,
        },
    }


async def fetch_tasks(
    *,
    session: AsyncSession,
    user: User | None,
    scope: str,
    settings: Settings,
    redis_helper: RedisHelper,
    owner_person_id: str,
    bypass_cache: bool = False,
    max_pages: int = 2,
) -> tuple[list[dict[str, Any]], bool]:
    """读取科研任务（按游标续页），返回 `(records, truncated)`；未配置令牌返回空列表。"""
    resolved_scope = resolve_integration_scope(user, scope)
    token = settings.research_token.strip()
    if not token:
        return [], False
    endpoints = await resolve_runtime_endpoints(session, settings)
    base = endpoints.get("research") or settings.research_base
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
        capability = str(row.get("capability") or "")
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
                "platform": "assistant",
                "kind": CAPABILITY_NAMES.get(capability, capability or "其他"),
                "state": task_state(completed_at=completed, status=str(row.get("status") or "")),
                "updated": format_upstream_minute(row.get("updated_at") or completed),
                "result": bool(row.get("has_result")),
                "units": int(row.get("processed_items") or 0),
                "owner": row_owner,
            }
        )
    return records, bool(res.get("truncated"))
