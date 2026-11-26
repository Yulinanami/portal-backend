"""科研助手与数据加工 /integration/v1 异步对接（未配置令牌返回标准 not_connected 空态）。"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

import httpx
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from portal.auth.sso_platforms import resolve_runtime_endpoints
from portal.core.config import Settings
from portal.core.constants import RESEARCH_CAPABILITIES
from portal.core.db import CST, cst_today_str
from portal.core.pagination import slice_page
from portal.core.redis import RedisHelper
from portal.db.models import User
from portal.integrations.base import (
    ScopedUpstreamCache,
    async_http_request,
    cst_now_iso,
    validate_base_url,
)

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
}
RECORD_DONE_STATES = {"succeeded", "completed", "success", "done", "finished"}


class IntegrationUnavailableError(RuntimeError):
    """集成令牌未配置或上游 /integration/v1 调用失败。"""


def _day(val: Any) -> str:
    text = str(val or "").strip()
    return text[:10] if len(text) >= 10 else ""


def _cst_minute(val: Any) -> str:
    """把上游 ISO 时间（含 +08:00）归一为 `YYYY-MM-DD HH:MM`。"""
    text = str(val or "").strip()
    if not text:
        return ""
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text[:16].replace("T", " ")
    if moment.tzinfo is not None:
        moment = moment.astimezone(CST)
    return moment.strftime("%Y-%m-%d %H:%M")


async def _fetch_integration_json(
    *,
    kind: str,
    base_url: str,
    token: str,
    path: str,
    params: dict[str, Any] | None,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool,
) -> dict[str, Any]:
    cleaned_token = token.strip()
    if not base_url.strip() or not cleaned_token:
        raise IntegrationUnavailableError("集成令牌未配置。")
    cleaned_base = validate_base_url(base_url, system=kind)
    cache = ScopedUpstreamCache(redis_helper, settings)

    async def _do_fetch() -> dict[str, Any]:
        try:
            resp = await async_http_request(
                method="GET",
                url=f"{cleaned_base}{path}",
                headers={
                    "Authorization": f"Bearer {cleaned_token}",
                    "Accept": "application/json",
                },
                params={k: v for k, v in (params or {}).items() if v not in (None, "")},
                timeout_seconds=8.0,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"连接失败：{exc}") from exc
        if resp.status_code >= 400:
            raise HTTPException(
                502 if resp.status_code >= 500 else resp.status_code,
                f"HTTP {resp.status_code}: {resp.text[:200]}",
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise HTTPException(502, "返回内容不是合法 JSON。") from exc
        if not isinstance(data, dict):
            raise HTTPException(502, "集成接口返回非 JSON 对象。")
        return data

    try:
        res = await cache.get_or_fetch(
            system=kind,
            scope="platform",
            path=path,
            params=params,
            ttl_seconds=settings.integration_cache_seconds,
            bypass_cache=bypass_cache,
            fetcher=_do_fetch,
        )
        return dict(res)
    except HTTPException as exc:
        raise IntegrationUnavailableError(str(exc.detail)) from exc


def _empty_research_payload(
    message: str,
    *,
    state: str = "not_connected",
    missing_field: str = "research_token",
    scope: str = "authorized",
) -> dict[str, Any]:
    """始终提供有效东八区 as_of 日期及空数组，防止 ResearchPage.vue 日期解析崩溃。"""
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


def _integration_scope_params(*, scope: str, user: User | None) -> dict[str, str] | None:
    """上游 /integration/v1 的范围参数：平台范围传 scope=platform，本人范围传 user=工号。"""
    if scope == "platform":
        return {"scope": "platform"}
    code = (user.employee_no or "").strip() if user is not None else ""
    return {"user": code} if code else None


def _missing_employee_no(*, scope: str, user: User | None) -> bool:
    if scope == "platform":
        return False
    return not (user is not None and (user.employee_no or "").strip())


async def fetch_research_overview(
    *,
    session: AsyncSession,
    user: User | None,
    scope: str,
    days: int,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    endpoints = await resolve_runtime_endpoints(session, settings)
    base = endpoints.get("research") or settings.research_base
    token = settings.research_token.strip()
    if not token:
        return _empty_research_payload("科研助手集成令牌尚未配置，当前展示空状态。")
    if _missing_employee_no(scope=scope, user=user):
        return _empty_research_payload(
            "当前账号未绑定院工号，无法读取本人范围的科研数据。",
            state="missing_employee_no",
            missing_field="employee_no",
        )

    scope_params = _integration_scope_params(scope=scope, user=user)
    try:
        stats, listing = await asyncio.gather(
            _fetch_integration_json(
                kind="assistant",
                base_url=base,
                token=token,
                path="/integration/v1/research/statistics",
                params=dict(scope_params or {}),
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
            ),
            _fetch_integration_json(
                kind="assistant",
                base_url=base,
                token=token,
                path="/integration/v1/research/literature",
                params={**(scope_params or {}), "limit": 100},
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
            ),
        )
    except IntegrationUnavailableError as exc:
        return _empty_research_payload(f"科研助手暂未连通：{exc}")

    daily_rows = stats.get("daily") or []
    snapshots = [
        {
            "date": r.get("date"),
            "added": int(r.get("added") or 0),
            "compiled": int(r.get("compiled") or 0),
        }
        for r in daily_rows
        if isinstance(r, dict)
    ]
    if days:
        snapshots = snapshots[-days:]

    sliced_daily = daily_rows[-days:] if days else daily_rows
    usage: list[dict[str, Any]] = []
    for row in sliced_daily:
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
                "created": _day(row.get("imported_at")),
                "compiled": _day(row.get("first_compiled_at")) or None,
                "updated": _day(row.get("updated_at")),
                "state": "已编译" if row.get("compile_status") == "compiled" else "待处理",
            }
        )

    source_dist = {
        SOURCE_LABELS.get(str(k), str(k)): int(v or 0)
        for k, v in (stats.get("source_distribution") or {}).items()
    }
    ov = stats.get("overview") or {}
    as_of = _day((stats.get("meta") or {}).get("as_of")) or cst_today_str()
    return {
        "overview": {
            "literature": int(ov.get("literature") or 0),
            "compiled": int(ov.get("compiled") or 0),
            "knowledge_pages": int(ov.get("knowledge_pages") or 0),
            "pending": int(ov.get("pending") or 0),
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
            "scope": "platform" if scope == "platform" else "authorized",
            "state": "ready",
            "sources": ["research"],
            "missing_fields": [],
            "as_of": as_of,
        },
    }


def _empty_data_statistics_payload(
    message: str,
    *,
    state: str = "not_connected",
    missing_field: str = "datahub_token",
    scope: str = "authorized",
) -> dict[str, Any]:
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


async def fetch_data_statistics(
    *,
    session: AsyncSession,
    user: User | None,
    scope: str,
    days: int,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    endpoints = await resolve_runtime_endpoints(session, settings)
    base = endpoints.get("data") or settings.effective_datahub_base
    token = settings.datahub_token.strip()

    if not token:
        return _empty_data_statistics_payload(
            "数据加工平台集成令牌尚未配置，当前展示空状态。"
        )
    if _missing_employee_no(scope=scope, user=user):
        return _empty_data_statistics_payload(
            "当前账号未绑定院工号，无法读取本人范围的数据加工统计。",
            state="missing_employee_no",
            missing_field="employee_no",
        )

    scope_params = _integration_scope_params(scope=scope, user=user)
    try:
        stats_res, acts_res = await asyncio.gather(
            _fetch_integration_json(
                kind="data",
                base_url=base,
                token=token,
                path="/integration/v1/data/statistics",
                params=dict(scope_params or {}),
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
            ),
            _fetch_integration_json(
                kind="data",
                base_url=base,
                token=token,
                path="/integration/v1/data/activities",
                params={**(scope_params or {}), "limit": 50},
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
            ),
        )
    except IntegrationUnavailableError as exc:
        return _empty_data_statistics_payload(
            f"数据加工平台暂未连通：{exc}",
            missing_field="datahub_unavailable",
        )

    daily = [
        {
            "date": r.get("date"),
            "datasets": int(r.get("datasets") or 0),
            "files": int(r.get("files") or 0),
            "pending": int(r.get("pending") or 0),
            "annotation": int(r.get("annotation") or 0),
            "generation": int(r.get("generation") or 0),
            "standard": int(r.get("standardized_datasets") or 0),
        }
        for r in (stats_res.get("daily") or [])
        if isinstance(r, dict)
    ]
    if days:
        daily = daily[-days:]

    acts = [
        {
            "date": _day(r.get("occurred_at")),
            "kind": EVENT_KINDS.get(str(r.get("kind") or ""), str(r.get("kind") or "加工动态")),
            "text": r.get("title") or "",
            "detail": r.get("summary") or "",
        }
        for r in (acts_res.get("items") or [])
        if isinstance(r, dict)
    ]
    meta = stats_res.get("meta") or {}
    as_of = _day(meta.get("as_of")) or cst_now_iso()[:10]
    return {
        "current": daily[-1] if daily else None,
        "daily": daily,
        "events": acts,
        "as_of": as_of,
        "state": "ready",
        "data_source": "integration",
        "frontend": {
            "snapshots": daily,
            "activities": acts,
            "type_distribution": stats_res.get("type_distribution") or {},
            "top_by_files": stats_res.get("top_by_files") or [],
            "storage_bytes": stats_res.get("storage_bytes"),
        },
        "notes": meta.get("notes") or [],
        "_meta": {
            "data_origin": "api",
            "storage": "upstream",
            "scope": "platform" if scope == "platform" else "authorized",
            "state": "ready",
            "sources": ["datahub"],
            "missing_fields": [],
            "as_of": as_of,
        },
    }


async def fetch_data_catalog(
    *,
    session: AsyncSession,
    user: User,
    params: dict[str, Any],
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    endpoints = await resolve_runtime_endpoints(session, settings)
    base = endpoints.get("data") or settings.effective_datahub_base
    token = settings.datahub_token.strip()
    if not token:
        paged = slice_page([], page=params.get("page", 1), page_size=params.get("page_size", 20))
        paged["state"] = "not_connected"
        paged["message"] = "数据加工平台集成令牌尚未配置，当前无数据集记录。"
        return paged

    platform_scope = params.get("scope") == "platform"
    user_code = (user.employee_no or "").strip()
    if not platform_scope and not user_code:
        paged = slice_page([], page=params.get("page", 1), page_size=params.get("page_size", 20))
        paged["state"] = "missing_employee_no"
        paged["message"] = "当前账号未绑定院工号，无法读取本人范围的数据集目录。"
        return paged
    query = {"scope": "platform"} if platform_scope else {"user": user_code}
    try:
        res = await _fetch_integration_json(
            kind="data",
            base_url=base,
            token=token,
            path="/integration/v1/data/datasets",
            params=query,
            settings=settings,
            redis_helper=redis_helper,
            bypass_cache=bypass_cache,
        )
    except IntegrationUnavailableError as exc:
        paged = slice_page([], page=params.get("page", 1), page_size=params.get("page_size", 20))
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
                "updated": _day(row.get("updated_at")),
                "source": "数据知识加工平台",
                "access": ACCESS_LABELS.get(mode, "需源平台授权"),
                "status": row.get("status") or "",
            }
        )

    q = str(params.get("q") or "").strip().casefold()
    category = str(params.get("type") or "")
    filtered = [
        it
        for it in items
        if (not category or category == "全部" or it["type"] == category)
        and (
            not q
            or q in (str(it["name"]) + str(it["topic"]) + str(it["description"])).casefold()
        )
    ]
    return slice_page(filtered, page=params.get("page", 1), page_size=params.get("page_size", 20))


async def fetch_personal_records(
    *,
    session: AsyncSession,
    user: User | None,
    scope: str,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
    limit: int = 100,
) -> dict[str, Any]:
    """汇总科研/数据两端的任务记录，供个人中心与工作台共用。"""
    if _missing_employee_no(scope=scope, user=user):
        return {
            "items": [],
            "summary": {"records": 0, "results": 0},
            "state": "missing_employee_no",
            "scope": scope or "self",
            "message": "当前账号未绑定院工号，无法读取本人范围的办理记录。",
        }

    endpoints = await resolve_runtime_endpoints(session, settings)
    scope_params = _integration_scope_params(scope=scope, user=user) or {}
    params = {**scope_params, "limit": limit}
    owner = str(user.id) if user is not None else ""
    targets = (
        (
            "assistant",
            endpoints.get("research") or settings.research_base,
            settings.research_token.strip(),
            "/integration/v1/research/tasks",
            CAPABILITY_NAMES,
            "capability",
        ),
        (
            "data",
            endpoints.get("data") or settings.effective_datahub_base,
            settings.datahub_token.strip(),
            "/integration/v1/data/tasks",
            TASK_KINDS,
            "type",
        ),
    )

    items: list[dict[str, Any]] = []
    errors: list[str] = []
    queried = 0
    for kind, base, token, path, label_map, code_field in targets:
        if not token:
            continue
        queried += 1
        try:
            res = await _fetch_integration_json(
                kind=kind,
                base_url=base,
                token=token,
                path=path,
                params=dict(params),
                settings=settings,
                redis_helper=redis_helper,
                bypass_cache=bypass_cache,
            )
        except IntegrationUnavailableError as exc:
            errors.append(str(exc))
            continue
        platform = "assistant" if kind == "assistant" else "data"
        for row in res.get("items") or []:
            if not isinstance(row, dict):
                continue
            task_id = str(row.get("task_id") or "").strip()
            if not task_id:
                continue
            code = str(row.get(code_field) or "")
            completed = row.get("first_succeeded_at") or row.get("first_completed_at")
            done = bool(completed) or str(row.get("status") or "") in RECORD_DONE_STATES
            items.append(
                {
                    "id": task_id,
                    "name": row.get("title") or "",
                    "platform": platform,
                    "kind": label_map.get(code, code or "其他"),
                    "state": "已完成" if done else "待处理",
                    "updated": _cst_minute(row.get("updated_at") or completed),
                    "result": bool(row.get("has_result")),
                    "units": int(row.get("processed_items") or 0),
                    "owner": owner,
                }
            )

    items.sort(key=lambda it: it["updated"], reverse=True)
    state = "not_connected" if queried == 0 else ("partial" if errors else "ready")
    return {
        "items": items,
        "summary": {
            "records": len(items),
            "results": sum(1 for it in items if it["result"]),
        },
        "state": state,
        "scope": "platform" if scope == "platform" else "self",
        "message": "；".join(errors),
    }
