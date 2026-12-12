"""科研助手概览与任务记录适配（`/integration/v1/research/*`）。"""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.config import Settings
from portal.core.constants import RESEARCH_CAPABILITIES
from portal.core.redis import RedisHelper
from portal.database import cst_today_str, release_readonly_session
from portal.models import User
from portal.schemas.common import TaskRecordResponse
from portal.schemas.research import (
    ResearchDailyPointResponse,
    ResearchEfficiencyResponse,
    ResearchFrontendResponse,
    ResearchKnowledgePageResponse,
    ResearchOverviewResponse,
    ResearchPaperResponse,
    ResearchStatsOverviewResponse,
    ResearchUsagePointResponse,
)
from portal.services.auth.sso_platforms import resolve_runtime_endpoints
from portal.services.integrations.base import (
    IntegrationUnavailableError,
    build_meta,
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
) -> tuple[ResearchOverviewResponse, dict[str, Any]]:
    """未配置令牌或缺少工号时的标准空态，`as_of` 始终为有效东八区日期。"""
    today = cst_today_str()
    model = ResearchOverviewResponse(
        overview=ResearchStatsOverviewResponse(
            literature=0, compiled=0, knowledge_pages=0, pending=0
        ),
        literature_daily=[],
        source_distribution={},
        recent_literature=[],
        capability_statistics=[],
        capabilities=list(RESEARCH_CAPABILITIES),
        coverage_from=None,
        frontend=ResearchFrontendResponse(
            research_papers=[],
            knowledge_pages=[],
            research_snapshots=[],
            research_usage=[],
            research_efficiency=[
                ResearchEfficiencyResponse(name=name, total=0, month=0, unit="")
                for name in CAPABILITY_NAMES.values()
            ],
            research_team_rankings=[],
            coverage_from=None,
        ),
        as_of=today,
        state=state,
        data_source="not_connected",
        message=message,
    )
    meta = build_meta(
        "research",
        scope=scope,
        missing=[missing_field],
        as_of=today,
        state=state,
        data_origin="portal",
        storage="none",
    )
    return model, meta


def _daily_increments(stats: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """源端 daily 为截至当日累计；相邻差分还原日增量，首日按当日量计。"""
    ordered: dict[str, dict[str, Any]] = {}
    for row in sorted(stats.get("daily") or [], key=lambda r: str(r.get("date") or "")):
        if not isinstance(row, dict):
            continue
        day = upstream_day(row.get("date"))
        if day:
            ordered[day] = row
    increments: dict[str, dict[str, Any]] = {}
    previous: dict[str, Any] | None = None
    for day, row in ordered.items():
        cur_tasks = row.get("completed_tasks") or {}
        if previous is None:
            increments[day] = {
                "added": int(row.get("added") or 0),
                "compiled": int(row.get("compiled") or 0),
                "completed": {k: int(v or 0) for k, v in cur_tasks.items()},
            }
        else:
            prev_tasks = previous.get("completed_tasks") or {}
            increments[day] = {
                "added": int(row.get("added") or 0) - int(previous.get("added") or 0),
                "compiled": int(row.get("compiled") or 0) - int(previous.get("compiled") or 0),
                "completed": {
                    code: int(count or 0) - int(prev_tasks.get(code) or 0)
                    for code, count in cur_tasks.items()
                },
            }
        previous = row
    return increments


def _build_trend_series(
    stats: dict[str, Any],
    *,
    dates: list[str],
    coverage: str,
) -> tuple[list[ResearchDailyPointResponse], list[ResearchUsagePointResponse]]:
    """生成带未接入断线（`None`）的日增量快照与能力使用序列。"""
    increments = _daily_increments(stats)
    snapshots: list[ResearchDailyPointResponse] = []
    usage: list[ResearchUsagePointResponse] = []
    for day in dates:
        covered = not coverage or day >= coverage
        point = increments.get(day) or {}
        snapshots.append(
            ResearchDailyPointResponse(
                date=day,
                added=int(point.get("added", 0)) if covered else None,
                compiled=int(point.get("compiled", 0)) if covered else None,
            )
        )
        completed = point.get("completed") or {}
        for code in CAPABILITY_NAMES:
            usage.append(
                ResearchUsagePointResponse(
                    date=day,
                    capability=code,
                    completed=int(completed.get(code) or 0) if covered else None,
                )
            )
    return snapshots, usage


async def _fetch_knowledge_pages(
    *,
    base: str,
    token: str,
    scope_params: dict[str, str] | None,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool,
) -> tuple[list[ResearchKnowledgePageResponse], bool]:
    """读取知识页面；若上游暂未实现该接口则温和降级并标记缺失。"""
    try:
        res = await fetch_integration_pages(
            system=SYSTEM,
            base_url=base,
            token=token,
            path=f"{BASE_PATH}/knowledge-pages",
            params=scope_params,
            settings=settings,
            redis_helper=redis_helper,
            bypass_cache=bypass_cache,
            page_size=200,
            max_pages=5,
        )
    except IntegrationUnavailableError:
        return [], True
    items = [
        ResearchKnowledgePageResponse(
            id=str(row.get("knowledge_page_id") or ""),
            name=str(row.get("title") or ""),
            papers=list(row.get("literature_ids") or []),
        )
        for row in (res.get("items") or [])
        if isinstance(row, dict)
    ]
    return items, False


async def fetch_overview(
    *,
    session: AsyncSession,
    user: User | None,
    scope: str,
    days: int,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> tuple[ResearchOverviewResponse, dict[str, Any]]:
    """科研助手概览：文献统计、文献与知识页并行读取，按范围区分平台/授权口径。"""
    resolved_scope = resolve_integration_scope(user, scope)
    resolved_label = scope_label(resolved_scope)
    endpoints = await resolve_runtime_endpoints(session, settings)
    await release_readonly_session(session)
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
    start_str, end_str, _ = cst_date_window(days)
    stat_params = {**(scope_params or {}), "from": start_str, "to": end_str}
    try:
        stats, listing, (knowledge, pages_missing) = await asyncio.gather(
            fetch_integration_json(
                system=SYSTEM,
                base_url=base,
                token=token,
                path=f"{BASE_PATH}/statistics",
                params=stat_params,
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
            ),
            fetch_integration_pages(
                system=SYSTEM,
                base_url=base,
                token=token,
                path=f"{BASE_PATH}/literature",
                params=scope_params,
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
                page_size=200,
                max_pages=5,
            ),
            _fetch_knowledge_pages(
                base=base,
                token=token,
                scope_params=scope_params,
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
            ),
        )
        coverage = upstream_day((stats.get("meta") or {}).get("coverage_from"))
        if coverage and coverage < start_str:
            stats = await fetch_integration_json(
                system=SYSTEM,
                base_url=base,
                token=token,
                path=f"{BASE_PATH}/statistics",
                params={**(scope_params or {}), "from": coverage, "to": end_str},
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
            )
            coverage = upstream_day((stats.get("meta") or {}).get("coverage_from")) or coverage
    except IntegrationUnavailableError as exc:
        return _empty_payload(f"科研助手暂未连通：{exc}", scope=resolved_label)

    as_of = upstream_day((stats.get("meta") or {}).get("as_of")) or cst_today_str()
    end_day: date | None = None
    try:
        end_day = date.fromisoformat(as_of)
    except ValueError:
        end_day = None
    _, _, calendar_days = cst_date_window(days, end_day=end_day)
    snapshots, usage = _build_trend_series(stats, dates=calendar_days, coverage=coverage)

    totals = stats.get("processed_totals") or {}
    efficiency = [
        ResearchEfficiencyResponse(
            name=name,
            total=int((totals.get(code) or {}).get("total") or 0),
            month=int((totals.get(code) or {}).get("month") or 0),
            unit=str((totals.get(code) or {}).get("unit") or ""),
        )
        for code, name in CAPABILITY_NAMES.items()
    ]

    papers: list[ResearchPaperResponse] = []
    for row in listing.get("items") or []:
        if not isinstance(row, dict):
            continue
        papers.append(
            ResearchPaperResponse(
                id=str(row.get("literature_id") or ""),
                name=str(row.get("title") or ""),
                source=str(
                    row.get("source_label")
                    or SOURCE_LABELS.get(str(row.get("source_channel") or ""), "")
                ),
                created=upstream_day(row.get("imported_at")),
                compiled=upstream_day(row.get("first_compiled_at")) or None,
                updated=upstream_day(row.get("updated_at")),
                state="已编译" if row.get("compile_status") == "compiled" else "待处理",
            )
        )

    source_dist = {
        SOURCE_LABELS.get(str(key), str(key)): int(value or 0)
        for key, value in (stats.get("source_distribution") or {}).items()
    }
    overview = stats.get("overview") or {}
    missing_fields: list[str] = []
    if pages_missing:
        missing_fields.append("knowledge_pages")
    if listing.get("truncated"):
        missing_fields.append("literature_truncated")

    model = ResearchOverviewResponse(
        overview=ResearchStatsOverviewResponse(
            literature=int(overview.get("literature") or 0),
            compiled=int(overview.get("compiled") or 0),
            knowledge_pages=int(overview.get("knowledge_pages") or 0),
            pending=int(overview.get("pending") or 0),
        ),
        literature_daily=snapshots,
        source_distribution=source_dist,
        recent_literature=sorted(papers, key=lambda p: p.updated, reverse=True)[:6],
        capability_statistics=usage,
        capabilities=list(RESEARCH_CAPABILITIES),
        coverage_from=coverage or None,
        frontend=ResearchFrontendResponse(
            research_papers=papers,
            knowledge_pages=knowledge,
            research_snapshots=snapshots,
            research_usage=usage,
            research_efficiency=efficiency,
            research_team_rankings=[],
            coverage_from=coverage or None,
        ),
        as_of=as_of,
        state="ready",
        data_source="integration",
    )
    meta = build_meta(
        "research",
        scope=resolved_label,
        missing=missing_fields,
        as_of=as_of,
    )
    return model, meta


async def fetch_tasks(
    *,
    session: AsyncSession,
    user: User | None,
    settings: Settings,
    redis_helper: RedisHelper,
    owner_person_id: str,
    bypass_cache: bool = False,
    max_pages: int = 2,
) -> tuple[list[TaskRecordResponse], bool]:
    """读取科研任务：超级管理员读平台全量，其他角色按本人工号读取。"""
    token = settings.research_token.strip()
    is_super = user is not None and user.role_code == "super_admin"
    emp = ((user.employee_no if user is not None else None) or "").strip()
    if not token or (not is_super and not emp):
        return [], False
    endpoints = await resolve_runtime_endpoints(session, settings)
    await release_readonly_session(session)
    base = endpoints.get("research") or settings.research_base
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
        extra_headers=None if is_super else {"X-On-Behalf-Of": emp},
        max_pages=max_pages,
    )

    records: list[TaskRecordResponse] = []
    for row in res.get("items") or []:
        if not isinstance(row, dict):
            continue
        task_id = str(row.get("task_id") or "").strip()
        if not task_id:
            continue
        capability = str(row.get("capability") or "")
        completed = row.get("first_succeeded_at") or row.get("first_completed_at")
        records.append(
            TaskRecordResponse(
                id=task_id,
                name=str(row.get("title") or ""),
                platform="assistant",
                kind=CAPABILITY_NAMES.get(capability, capability or "其他"),
                state=task_state(completed_at=completed, status=str(row.get("status") or "")),
                updated=format_upstream_minute(row.get("updated_at") or completed),
                result=bool(row.get("has_result")),
                units=int(row.get("processed_items") or 0),
                owner=owner_person_id,
                url=row.get("detail_url"),
            )
        )
    return records, bool(res.get("truncated"))


NOTIFY_LIMIT = 200
NOTIFY_MAX = 2000


async def fetch_notifications(
    *,
    session: AsyncSession,
    user: User,
    since: str | None,
    settings: Settings,
    redis_helper: RedisHelper,
) -> dict[str, Any] | None:
    """按游标增量拉取本人科研助手真实通知；未配置令牌或无工号返回 None。"""
    token = settings.research_token.strip()
    emp = (user.employee_no or "").strip()
    if not token or not emp:
        return None
    endpoints = await resolve_runtime_endpoints(session, settings)
    await release_readonly_session(session)
    base = endpoints.get("research") or settings.research_base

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
            extra_headers={"X-On-Behalf-Of": emp},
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
