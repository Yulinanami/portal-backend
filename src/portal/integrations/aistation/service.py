"""AIStation 算力业务适配：全量续页、跨类型时间排序、资源驾驶舱与个人算力服务。"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as dt_time
from typing import Any

import orjson
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from portal.auth.sso_platforms import resolve_runtime_endpoints
from portal.core.config import Settings
from portal.core.db import CST, release_readonly_session
from portal.core.pagination import slice_page
from portal.core.redis import RedisHelper
from portal.db.models import User
from portal.integrations.aistation.client import (
    AsyncAIStationClient,
    fmt_epoch_ms,
    parse_sort_epoch,
    utc_api_stamp,
)
from portal.integrations.aistation.sm2 import AIStationError
from portal.integrations.base import build_result_meta, cst_now_iso

COMPUTE_KINDS = {
    "development": "开发实例",
    "training": "训练作业",
    "workflow": "工作流",
    "inference": "推理服务",
}
DEV_STATES: dict[str, str] = {
    "ImagePulling": "镜像拉取中",
    "Running": "运行中",
    "Timeout": "已超时",
    "DatasetPulling": "数据拉取中",
    "Pause": "已暂停",
    "Pending": "等待中",
    "Error": "异常",
    "Halt": "已停止",
}
_WP_STATUS_TTL = 60


def _dev_state(value: Any) -> str:
    text = str(value or "").strip()
    return DEV_STATES.get(text, text or "-")


def _format_duration(value: Any) -> Any:
    """将 AIStation 返回的运行秒数格式化为可读时长。"""
    if value in (None, ""):
        return None
    try:
        total = int(float(value))
    except (TypeError, ValueError):
        return value
    if total < 0:
        return None
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days}天{hours}小时" if hours else f"{days}天"
    if hours:
        return f"{hours}小时{minutes}分" if minutes else f"{hours}小时"
    return f"{minutes}分钟"


def _classify_failure(exc: Exception) -> str:
    text = str(exc or "").upper()
    if getattr(exc, "status_code", None) == 403 or any(
        m in text for m in ("HTTP 403", "FORBIDDEN", "PERMISSION", "权限")
    ):
        return "permission"
    return "unavailable"


def _num(val: Any) -> float:
    try:
        return float(val or 0)
    except (TypeError, ValueError):
        return 0.0


def _parse_worker_spec(row: dict[str, Any]) -> tuple[Any, Any]:
    raw = row.get("config")
    if isinstance(raw, str):
        try:
            raw = orjson.loads(raw)
        except orjson.JSONDecodeError:
            raw = {}
    if not isinstance(raw, dict):
        return None, None
    worker = raw.get("worker")
    if not isinstance(worker, dict):
        worker = next((v for v in raw.values() if isinstance(v, dict)), {})
    return worker.get("cpuNum"), worker.get("acceleratorCardNum")


def normalize_job_row(kind: str, r: dict[str, Any]) -> dict[str, Any]:
    """统一训练作业、开发实例与工作流为标准任务行结构（携带内部排序时间戳）。"""
    if kind == "训练作业":
        cpu, gpu = _parse_worker_spec(r)
        cpu = r.get("cpuNum") if r.get("cpuNum") is not None else cpu
        gpu = r.get("acceleratorCardNum") if r.get("acceleratorCardNum") is not None else gpu
        rid = r.get("id") or r.get("jobId")
        name = r.get("name") or r.get("jobName")
        state = r.get("status") or r.get("jobStatus")
        owner = r.get("userName") or r.get("account") or ""
        group = r.get("resGroupName") or ""
        raw_upd = r.get("updateTime") or r.get("createTime")
        created = fmt_epoch_ms(r.get("createTime"))
        updated = fmt_epoch_ms(raw_upd)
        image, env, runtime = r.get("image") or "", r.get("jobType") or "", r.get("runTime")
        card = r.get("acceleratorCardType") or ""
    elif kind == "开发实例":
        rid = r.get("wpId") or r.get("id")
        name = r.get("wpName") or r.get("name")
        state = _dev_state(r.get("wpStatus") or r.get("status"))
        owner = r.get("userName") or ""
        group = r.get("groupId") or ""
        cpu, gpu = r.get("cpu"), r.get("acceleratorCard")
        created_raw = r.get("createDateTime")
        created = fmt_epoch_ms(created_raw) or str(created_raw or "")
        raw_upd = r.get("updateTime") or created_raw or ""
        updated = fmt_epoch_ms(r.get("updateTime")) or created
        image = r.get("image") or ""
        env = r.get("frameWork") or ""
        runtime = _format_duration(r.get("runTime"))
        card = r.get("acceleratorCardType") or ""
    else:
        rid = r.get("id") or r.get("wfId")
        name = r.get("name") or r.get("wfName") or r.get("workflowName")
        state = r.get("status") or ""
        owner = r.get("userName") or r.get("userAccount") or ""
        group = r.get("groupId") or ""
        cpu = gpu = None
        raw_upd = r.get("createTime")
        created = updated = fmt_epoch_ms(raw_upd) or str(raw_upd or "")
        image, env, runtime = "", "", None
        card = ""

    return {
        "id": str(rid or ""),
        "name": name or "-",
        "kind": kind,
        "state": state or "-",
        "owner": owner,
        "ownerName": owner,
        "group": group,
        "cpu": cpu,
        "gpu": gpu,
        "cardModel": card,
        "environment": env,
        "image": image,
        "queue": group,
        "priority": None,
        "runtime": runtime,
        "created": created,
        "updated": updated,
        "_sort_ts": parse_sort_epoch(raw_upd),
    }


def _strip_internal_sort(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in r.items() if k != "_sort_ts"} for r in rows]


async def make_aistation_client(
    session: AsyncSession,
    *,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> AsyncAIStationClient:
    endpoints = await resolve_runtime_endpoints(session, settings)
    await release_readonly_session(session)
    portal_base = endpoints.get("compute") or settings.effective_aistation_base
    return AsyncAIStationClient(
        portal_base=portal_base,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass_cache,
    )


@dataclass(slots=True)
class _JobsBatch:
    items: list[dict[str, Any]]
    counts: dict[str, int]
    failed_sources: list[str]
    truncated: bool


async def _fetch_dev_status_map(client: AsyncAIStationClient) -> dict[str, dict[str, Any]]:
    """拉取开发实例状态与运行时长映射；无权限时静默缓存空结果 60s 避免重复打失败请求。"""
    cache_key = "portal:cache:aistation:wp_status_map"
    if not client.bypass_cache:
        cached = await client.redis.get_json(cache_key)
        if isinstance(cached, dict):
            return cached
    mapping: dict[str, dict[str, Any]] = {}
    try:
        rows, _ = await client.fetch_all_pages(
            "/iresource/v1/work-platform/status",
            page_size=100,
            scope="platform",
        )
        for row in rows:
            wp_id = row.get("wpId")
            if wp_id:
                mapping[str(wp_id)] = row
    except AIStationError:
        mapping = {}
    await client.redis.set_json(cache_key, mapping, ttl_seconds=_WP_STATUS_TTL)
    return mapping


async def _fetch_all_jobs(
    client: AsyncAIStationClient,
    *,
    account: str | None = None,
) -> _JobsBatch:
    """跨训练/开发/工作流全量续页拉取，按时间倒序合并并透传局部失败与截断状态。"""
    scope = f"u:{account}" if account else "platform"
    train_params: dict[str, Any] = {"statusFlag": 2}
    if account:
        uid = await client.resolve_user_id(account)
        if not uid:
            return _JobsBatch(
                items=[],
                counts={"training": 0, "development": 0, "workflow": 0},
                failed_sources=[],
                truncated=False,
            )
        train_params["userId"] = uid

    results = await asyncio.gather(
        client.fetch_all_pages("/iresource/v1/train", base_params=train_params, scope=scope),
        client.fetch_all_pages("/iresource/v1/work-platform/base", scope=scope),
        client.fetch_all_pages("/iresource/v1/workflows", scope=scope),
        _fetch_dev_status_map(client),
        return_exceptions=True,
    )
    dev_status_map = results[3] if isinstance(results[3], dict) else {}

    merged: list[dict[str, Any]] = []
    counts = {"training": 0, "development": 0, "workflow": 0}
    failed_sources: list[str] = []
    truncated = False
    ok_sources = 0

    for idx, (kind, count_key) in enumerate(
        (("训练作业", "training"), ("开发实例", "development"), ("工作流", "workflow"))
    ):
        res = results[idx]
        if isinstance(res, BaseException):
            failed_sources.append(count_key)
            continue
        ok_sources += 1
        rows, src_truncated = res
        if src_truncated:
            truncated = True
        for raw in rows:
            enriched = raw
            if kind == "开发实例":
                extra = dev_status_map.get(str(raw.get("wpId") or ""))
                if extra:
                    enriched = {
                        **raw,
                        **{k: v for k, v in extra.items() if v not in (None, "")},
                    }
            row = normalize_job_row(kind, enriched)
            if account and kind != "训练作业" and str(row.get("owner") or "") != account:
                continue
            merged.append(row)
            counts[count_key] += 1

    if ok_sources == 0:
        raise AIStationError("AIStation 任务接口不可用")

    merged.sort(key=lambda item: float(item.get("_sort_ts") or 0.0), reverse=True)
    return _JobsBatch(
        items=_strip_internal_sort(merged),
        counts=counts,
        failed_sources=failed_sources,
        truncated=truncated,
    )


async def _fetch_metering_rows(
    client: AsyncAIStationClient,
    *,
    days: int,
    account: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """完整续页读取集群或个人计量流水，支持 days 或精确起止毫秒区间。"""
    end = int(end_ms) if end_ms is not None else int(time.time() * 1000)
    start = int(start_ms) if start_ms is not None else end - int(days) * 86400 * 1000
    params: dict[str, Any] = {"startTime": start, "endTime": end}
    scope = f"u:{account}" if account else "platform"
    if account:
        uid = await client.resolve_user_id(account)
        if not uid:
            return [], False
        params["userId"] = uid
    return await client.fetch_all_pages(
        "/imonitor/v1/report/task-statistics-info",
        base_params=params,
        page_size=200,
        scope=scope,
    )


async def fetch_cluster_overview(client: AsyncAIStationClient) -> dict[str, Any]:
    nodes_raw = await client.cached_api("/imonitor/v1/north-interface/node-info-latest") or []
    node_meta: dict[str, dict[str, Any]] = {}
    try:
        nlist = await client.cached_api("/iresource/v1/node") or {}
        for n in nlist.get("data") or []:
            if isinstance(n, dict) and n.get("nodeName"):
                node_meta[str(n["nodeName"])] = n
    except AIStationError:
        pass

    cards: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    for node in nodes_raw if isinstance(nodes_raw, list) else []:
        if not isinstance(node, dict):
            continue
        host = str(node.get("hostName") or "unknown")
        meta = node_meta.get(host) or {}
        card_type = str(meta.get("cardType") or "GPU")
        online = str(node.get("status") or "").lower() == "up"
        for gpu in node.get("gpuData") or []:
            if not isinstance(gpu, dict):
                continue
            cards.append(
                {
                    "id": str(gpu.get("uuid") or "")[-8:],
                    "name": card_type,
                    "host": host,
                    "utilization": gpu.get("utilizationGpu"),
                    "memoryUsage": gpu.get("gpuMemoryUsage"),
                    "memoryTotal": gpu.get("memoryTotal"),
                    "memoryUsed": gpu.get("memoryUsed"),
                    "temperature": gpu.get("temperatureGpu"),
                    "power": gpu.get("powerDraw"),
                    "status": "在线" if online else "离线",
                }
            )
        nodes.append(
            {
                "name": host,
                "ip": node.get("nodeIp"),
                "status": "在线" if online else "离线",
                "cpuUsage": node.get("cpuUsage"),
                "memUsage": node.get("memUsage"),
                "gpuUsed": node.get("gpuUsed"),
                "gpuTotal": node.get("gpuTotal"),
                "cpuUsed": node.get("cpuUsed"),
                "cpuTotal": node.get("cpuTotal"),
                "cardType": card_type,
            }
        )
    return {
        "takenAt": utc_api_stamp(),
        "cards": cards,
        "nodes": nodes,
        "models": sorted({c["name"] for c in cards}),
    }


async def _fetch_daily_usage_series(
    client: AsyncAIStationClient, days: int
) -> tuple[list[dict[str, Any]], bool]:
    rows, truncated = await _fetch_metering_rows(client, days=days)
    buckets: dict[str, dict[str, Any]] = {}
    for row in rows:
        day: str | None = None
        for key in ("startTime", "createTime", "dateTime", "statisticsTime", "time"):
            val = row.get(key)
            if isinstance(val, (int, float)):
                day = datetime.fromtimestamp(val / 1000.0, CST).strftime("%Y-%m-%d")
                break
            if isinstance(val, str) and len(val) >= 10 and val[4] == "-":
                day = val[:10]
                break
        if not day:
            continue
        item = buckets.setdefault(day, {"date": day, "gpuHour": 0.0, "cpuHour": 0.0})
        item["gpuHour"] += _num(row.get("gpuHour"))
        item["cpuHour"] += _num(row.get("cpuHour"))
    return [buckets[k] for k in sorted(buckets)], truncated


async def _fetch_rankings(
    client: AsyncAIStationClient, days: int
) -> tuple[list[dict[str, Any]], bool]:
    rows, truncated = await _fetch_metering_rows(client, days=days)
    agg: dict[str, dict[str, Any]] = {}
    for r in rows:
        name = str(r.get("userGroupName") or r.get("userName") or "未分组")
        item = agg.setdefault(name, {"name": name, "gpuHour": 0.0, "cpuHour": 0.0})
        item["gpuHour"] += _num(r.get("gpuHour"))
        item["cpuHour"] += _num(r.get("cpuHour"))
    return sorted(agg.values(), key=lambda x: -float(x["gpuHour"])), truncated


async def fetch_dashboard_resources(
    *,
    session: AsyncSession,
    settings: Settings,
    redis_helper: RedisHelper,
    params: dict[str, Any],
    days: int,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    """平台算力资源总览：同时返回 sections 与 ResourceView.vue 所需的 dashboard（修复 F13/F14）。"""
    client = await make_aistation_client(
        session, settings=settings, redis_helper=redis_helper, bypass_cache=bypass_cache
    )
    sections: dict[str, Any] = {
        "cards": {"state": "not_connected", "data": [], "message": "AIStation 未连接"},
        "nodes": {"state": "not_connected", "data": []},
        "allocation": {"state": "not_connected", "data": [], "message": "未取到加速卡占用数据"},
        "window": {"state": "not_connected", "data": None, "message": "未取到利用率区间数据"},
        "average": {"state": "not_connected", "data": None, "message": "未取到 24h 平均利用率"},
        "performance": {"state": "not_connected", "data": [], "message": "暂无计量记录"},
        "network": {"state": "ready", "data": []},
    }
    models: list[str] = []

    try:
        cluster = await fetch_cluster_overview(client)
        all_cards = cluster["cards"]
        models = cluster["models"]
        selected = str(params.get("gpu_model") or "all")
        filtered_cards = (
            all_cards
            if selected in ("", "all")
            else [c for c in all_cards if c.get("name") == selected]
        )
        sections["cards"] = {"state": "ready", "data": filtered_cards}
        sections["nodes"] = {"state": "ready", "data": cluster["nodes"]}
    except AIStationError as exc:
        sections["cards"]["message"] = str(exc)
        return build_result_meta(
            {
                "sections": sections,
                "gpu_model": str(params.get("gpu_model") or "all"),
                "card_models": [],
                "message": f"AIStation 不可用：{exc}",
                "dashboard": {
                    "scope": "authorized",
                    "counts": {"training": 0, "development": 0, "workflow": 0, "inference": 0},
                    "stats": {"running": None, "pending": None},
                    "rankings": [],
                    "jobs": [],
                },
                "frontend": {"compute_resource_live": sections},
            },
            "aistation",
            scope="authorized",
            missing=list(sections),
        )

    ppu = settings.aistation_ppu_type.strip()
    if not ppu:
        try:
            card_models = await client.cached_api("/imonitor/v1/north-interface/card-model") or []
            if isinstance(card_models, list) and card_models:
                ppu = str(card_models[0])
        except AIStationError:
            ppu = ""

    if ppu:
        async def _load_alloc() -> None:
            raw = await client.cached_api(
                "/imonitor/v1/cluster/current-usage-overview", params={"ppu-type": ppu}
            ) or {}
            alloc_rows: list[Any] = []
            if isinstance(raw, dict):
                for val in raw.values():
                    if isinstance(val, list):
                        alloc_rows.extend(val)
            sections["allocation"] = {"state": "ready", "data": alloc_rows, "ppuType": ppu}

        async def _load_win() -> None:
            w = await client.cached_api(
                "/imonitor/v1/cluster/current-usage-percent", params={"ppu-type": ppu}
            )
            sections["window"] = {"state": "ready", "data": w, "ppuType": ppu}

        async def _load_avg() -> None:
            avg = await client.cached_api(
                "/imonitor/v1/cluster/current-usage-average", params={"ppu-type": ppu}
            )
            sections["average"] = (
                {"state": "ready", "data": avg, "ppuType": ppu}
                if avg
                else {
                    "state": "empty",
                    "data": None,
                    "message": "平台未返回平均值（无运行任务）",
                    "ppuType": ppu,
                }
            )

        for key, coro in (
            ("allocation", _load_alloc()),
            ("window", _load_win()),
            ("average", _load_avg()),
        ):
            try:
                await coro
            except AIStationError as exc:
                sections[key]["message"] = str(exc)
    else:
        for key in ("allocation", "window", "average"):
            sections[key]["message"] = "未取到加速卡型号（card-model 不可用）"

    extra_missing: list[str] = []
    try:
        series, perf_truncated = await _fetch_daily_usage_series(client, days)
        sections["performance"] = (
            {"state": "ready", "data": series}
            if series
            else {"state": "empty", "data": [], "message": f"平台近 {days} 天无计量记录"}
        )
        if perf_truncated:
            extra_missing.append("performance_truncated")
    except AIStationError as exc:
        sections["performance"]["message"] = str(exc)

    job_counts: dict[str, int] = {"training": 0, "development": 0, "workflow": 0, "inference": 0}
    job_items: list[dict[str, Any]] = []
    stats_out: dict[str, Any] = {
        "running": None,
        "pending": None,
        "unTerminatedNum": None,
        "acceleratorCardNum": None,
        "cpuNum": None,
    }
    rankings_list: list[dict[str, Any]] = []

    try:
        jobs_batch = await _fetch_all_jobs(client)
        job_items = jobs_batch.items
        job_counts.update(jobs_batch.counts)
        extra_missing.extend(f"jobs.{src}" for src in jobs_batch.failed_sources)
        if jobs_batch.truncated:
            extra_missing.append("jobs_truncated")
    except AIStationError:
        extra_missing.append("jobs")

    try:
        stats_raw = await client.cached_api("/iresource/v1/train/job-statistic-info") or {}
        stats_out = {
            "running": stats_raw.get("running", 0),
            "pending": stats_raw.get("pending", 0),
            "unTerminatedNum": stats_raw.get("unTerminatedNum", 0),
            "acceleratorCardNum": stats_raw.get("acceleratorCardNum", 0),
            "cpuNum": stats_raw.get("cpuNum", 0),
        }
    except AIStationError:
        extra_missing.append("training_summary")

    try:
        rankings_list, rank_truncated = await _fetch_rankings(client, days)
        if rank_truncated:
            extra_missing.append("rankings_truncated")
    except AIStationError:
        extra_missing.append("rankings")

    missing = [k for k, v in sections.items() if (v or {}).get("state") == "not_connected"]
    for field in extra_missing:
        if field not in missing:
            missing.append(field)
    message = (
        "数据来自 AIStation 实时接口（平台总览）。"
        if not missing
        else f"AIStation 部分区块未取到或截断：{'、'.join(missing)}"
    )
    dashboard = {
        "scope": "authorized",
        "counts": job_counts,
        "stats": stats_out,
        "rankings": rankings_list,
        "jobs": job_items,
    }
    return build_result_meta(
        {
            "sections": sections,
            "dashboard": dashboard,
            "gpu_model": str(params.get("gpu_model") or "all"),
            "card_models": models,
            "days": days,
            "as_of": cst_now_iso(),
            "message": message,
            "frontend": {"compute_resource_live": sections},
        },
        "aistation",
        scope="authorized",
        missing=missing,
    )


async def fetch_dashboard_rankings(
    *,
    session: AsyncSession,
    settings: Settings,
    redis_helper: RedisHelper,
    params: dict[str, Any],
    days: int,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    scope = str(params.get("scope") or "department")
    if scope not in ("department", "group"):
        raise HTTPException(400, "排行范围不正确。")

    if scope == "department":
        return build_result_meta(
            {
                "items": [],
                "total": 0,
                "scope": scope,
                "days": days,
                "message": "AIStation 计量接口暂未返回部门维度，请切换至课题组视角查看排行。",
            },
            "aistation",
            scope="authorized",
            missing=["department_mapping"],
        )

    client = await make_aistation_client(
        session, settings=settings, redis_helper=redis_helper, bypass_cache=bypass_cache
    )
    missing: list[str] = []
    truncated = False
    try:
        items, truncated = await _fetch_rankings(client, days)
    except AIStationError:
        items = []
        missing.append("rankings")
    if not items and not missing:
        missing.append("metering_data")
    if truncated:
        missing.append("rankings_truncated")
    msg = (
        f"数据来自 AIStation 实时计量接口（按课题组聚合 {days} 天）。"
        if items
        else (
            "AIStation 计量接口暂不可用。"
            if "rankings" in missing
            else f"AIStation 近 {days} 天无计量数据。"
        )
    )
    return build_result_meta(
        {
            "items": items,
            "total": len(items),
            "scope": scope,
            "days": days,
            "truncated": truncated,
            "message": msg,
        },
        "aistation",
        scope="authorized",
        missing=missing,
    )


async def _fetch_inference_services(
    client: AsyncAIStationClient,
    *,
    user: User,
    is_super: bool,
    emp: str,
) -> tuple[list[dict[str, Any]] | None, bool, str, list[str]]:
    """拉取实时推理服务列表（供列表页与算力概览共用），
    返回 (items_or_none, truncated, msg, missing)。
    """
    try:
        raw_svcs, truncated = await client.fetch_all_pages(
            "/appstore/v1/store/app_list",
            post_body_mode=True,
            page_size=50,
        )
        ai_uid: Any | None = None
        if not is_super and any(
            isinstance(r, dict) and r.get("userId") is not None for r in raw_svcs
        ):
            ai_uid = await client.resolve_user_id(emp)
        items: list[dict[str, Any]] = []
        for r in raw_svcs:
            if not is_super:
                if r.get("userId") is not None:
                    if ai_uid is None or str(r.get("userId")) != str(ai_uid):
                        continue
                else:
                    acct = str(
                        r.get("account")
                        or r.get("userAccount")
                        or r.get("createUser")
                        or r.get("userName")
                        or ""
                    ).strip()
                    if acct != emp:
                        continue
            owner_val = str(
                r.get("userName") or r.get("account") or r.get("userAccount") or ""
            )
            if not is_super and owner_val not in (emp, user.name, str(user.id)):
                owner_val = emp
            items.append(
                {
                    "id": str(r.get("appId") or r.get("id") or ""),
                    "name": r.get("appName") or r.get("name") or "-",
                    "model": r.get("appLabel") or "",
                    "version": r.get("version") or "",
                    "state": r.get("deploy") or r.get("status") or "",
                    "replicas": r.get("replicas"),
                    "cpu": r.get("cpu"),
                    "gpu": r.get("gpu"),
                    "engine": r.get("appType") or "",
                    "entry_state": r.get("status") or "",
                    "owner": owner_val,
                    "updated": fmt_epoch_ms(r.get("updateTime") or r.get("createTime")),
                }
            )
        missing = ["services_truncated"] if truncated else []
        return items, truncated, "数据来自 AIStation 实时接口。", missing
    except AIStationError as exc:
        if _classify_failure(exc) == "permission":
            return None, False, "推理服务接口当前账号无权限，暂无数据。", ["service_api_permission"]
        return None, False, "推理服务接口暂不可用，未取到数据。", ["service_unavailable"]


async def fetch_compute_overview(
    *,
    session: AsyncSession,
    user: User,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
    include_services: bool = True,
) -> dict[str, Any]:
    is_super = user.role_code == "super_admin"
    emp = (user.employee_no or "").strip()
    if not is_super and not emp:
        raise HTTPException(400, "当前账号缺少工号，无法查看算力服务概览。")
    account = None if is_super else emp
    scope = "authorized" if is_super else "self"

    client = await make_aistation_client(
        session, settings=settings, redis_helper=redis_helper, bypass_cache=bypass_cache
    )

    services: list[dict[str, Any]] | None = None
    svc_msg = "本次查询未读取推理服务。"
    svc_missing: list[str] = []
    svc_state = "not_connected"

    async def _load_services() -> tuple[list[dict[str, Any]] | None, bool, str, list[str]]:
        try:
            return await asyncio.wait_for(
                _fetch_inference_services(client, user=user, is_super=is_super, emp=emp),
                timeout=8.0,
            )
        except TimeoutError:
            return None, False, "推理服务接口暂不可用，未取到数据。", ["service_unavailable"]

    try:
        if include_services:
            jobs_batch, (services, _svc_trunc, svc_msg, svc_missing) = await asyncio.gather(
                _fetch_all_jobs(client, account=account),
                _load_services(),
            )
            svc_state = "failed" if services is None else "ready"
        else:
            jobs_batch = await _fetch_all_jobs(client, account=account)
        jobs, counts = jobs_batch.items, jobs_batch.counts
        training_jobs = [r for r in jobs if r.get("kind") == "训练作业"]
        missing_ov: list[str] = [f"jobs.{src}" for src in jobs_batch.failed_sources]
        if jobs_batch.truncated:
            missing_ov.append("jobs_truncated")
        for m in svc_missing:
            if m not in missing_ov:
                missing_ov.append(m)
        if account:
            active = [
                r
                for r in training_jobs
                if str(r.get("state") or "").upper()
                not in ("STOPPED", "SUCCEEDED", "FAILED", "已停止", "已完成", "失败")
            ]
            stats_out = {
                "running": sum(
                    1
                    for r in training_jobs
                    if str(r.get("state") or "").upper() in ("RUNNING", "RUN", "运行中")
                ),
                "pending": sum(
                    1
                    for r in training_jobs
                    if str(r.get("state") or "").upper()
                    in ("QUEUED", "PENDING", "WAITING", "排队中")
                ),
                "unTerminatedNum": len(active),
                "acceleratorCardNum": sum(int(_num(r.get("gpu"))) for r in active),
                "cpuNum": sum(int(_num(r.get("cpu"))) for r in active),
            }
            message = "数据来自 AIStation 实时接口（本人任务）。"
        else:
            raw_stats = await client.cached_api("/iresource/v1/train/job-statistic-info") or {}
            stats_out = {
                "running": raw_stats.get("running", 0),
                "pending": raw_stats.get("pending", 0),
                "unTerminatedNum": raw_stats.get("unTerminatedNum", 0),
                "acceleratorCardNum": raw_stats.get("acceleratorCardNum", 0),
                "cpuNum": raw_stats.get("cpuNum", 0),
            }
            message = "数据来自 AIStation 实时接口。"
        return build_result_meta(
            {
                "counts": {
                    **counts,
                    "inference": None if services is None else len(services),
                },
                "sections": {
                    "training": {"state": "ready", "data": training_jobs},
                    "training_summary": {"state": "ready", "data": stats_out},
                    "inference": {
                        "state": svc_state,
                        "message": svc_msg,
                        "missing_fields": svc_missing,
                    },
                },
                "job_stats": stats_out,
                "jobs": jobs,
                "message": message,
                "scope": scope,
                "truncated": jobs_batch.truncated,
                "frontend": {
                    "compute_jobs": jobs,
                    "compute_services": services or [],
                    "aistation": {"job_stats": stats_out, "images": []},
                },
            },
            "aistation",
            scope=scope,
            missing=missing_ov,
        )
    except AIStationError as exc:
        return build_result_meta(
            {
                "counts": {
                    "development": None,
                    "training": None,
                    "workflow": None,
                    "inference": None,
                },
                "sections": {
                    "training": {"state": "not_connected", "data": [], "message": str(exc)},
                    "training_summary": {"state": "not_connected", "data": None},
                    "inference": {
                        "state": svc_state,
                        "message": svc_msg,
                        "missing_fields": svc_missing,
                    },
                },
                "job_stats": {
                    "running": None,
                    "pending": None,
                    "unTerminatedNum": None,
                    "acceleratorCardNum": None,
                    "cpuNum": None,
                },
                "jobs": [],
                "message": f"AIStation 未连接：{exc}",
                "scope": scope,
            },
            "aistation",
            scope=scope,
            missing=["training", "training_summary", *svc_missing],
        )


async def fetch_compute_jobs_or_services(
    *,
    session: AsyncSession,
    user: User,
    settings: Settings,
    redis_helper: RedisHelper,
    params: dict[str, Any],
    list_kind: str,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    is_super = user.role_code == "super_admin"
    emp = (user.employee_no or "").strip()
    if not is_super and not emp:
        raise HTTPException(400, "当前账号缺少工号，无法查看算力任务与服务。")
    account = None if is_super else emp

    client = await make_aistation_client(
        session, settings=settings, redis_helper=redis_helper, bypass_cache=bypass_cache
    )
    items: list[dict[str, Any]] = []
    missing: list[str] = []
    message = "数据来自 AIStation 实时接口。"

    truncated = False
    if list_kind == "compute_jobs":
        try:
            jobs_batch = await _fetch_all_jobs(client, account=account)
            items = jobs_batch.items
            truncated = jobs_batch.truncated
            missing.extend(f"jobs.{src}" for src in jobs_batch.failed_sources)
            if truncated:
                missing.append("jobs_truncated")
        except AIStationError:
            items = []
            missing = ["aistation_unavailable"]
            message = "AIStation 暂不可用，未取到任务数据。"
    else:
        svc_items, truncated, message, missing = await _fetch_inference_services(
            client, user=user, is_super=is_super, emp=emp
        )
        items = svc_items or []

    q = str(params.get("q") or "").casefold()
    status = str(params.get("status") or "")
    kind = str(params.get("kind") or "")
    kind_label = COMPUTE_KINDS.get(kind, kind)
    filtered = [
        r
        for r in items
        if q in str(r.get("name") or "").casefold()
        and (not status or status == r.get("state"))
        and (not kind_label or kind_label == r.get("kind"))
    ]
    paged = slice_page(filtered, page=params.get("page", 1), page_size=params.get("page_size", 20))
    paged["message"] = message
    paged["truncated"] = truncated
    paged["frontend"] = {"aistation": {"self_usage": {}}}
    return build_result_meta(
        paged,
        "aistation",
        scope="authorized" if is_super else "self",
        missing=missing,
    )


async def fetch_compute_images(
    *,
    session: AsyncSession,
    settings: Settings,
    redis_helper: RedisHelper,
    params: dict[str, Any],
    bypass_cache: bool = False,
) -> dict[str, Any]:
    client = await make_aistation_client(
        session, settings=settings, redis_helper=redis_helper, bypass_cache=bypass_cache
    )
    items: list[dict[str, Any]] = []
    missing: list[str] = []
    message = "数据来自 AIStation 实时接口。"
    truncated = False
    try:
        raw_imgs, truncated = await client.fetch_all_pages("/iresource/v1/images/all", page_size=50)
        items = [
            {
                "id": str(r.get("id") or r.get("imageId") or ""),
                "name": r.get("name") or r.get("imageName") or "-",
                "size": r.get("size") if isinstance(r.get("size"), str) else "",
                "source": r.get("source") or r.get("userName") or "AIStation",
                "description": r.get("description") or "",
            }
            for r in raw_imgs
        ]
        if truncated:
            missing.append("images_truncated")
    except AIStationError as exc:
        if _classify_failure(exc) == "permission":
            message = "AIStation 镜像接口当前账号无权限，暂无数据。"
            missing = ["images_api_permission"]
        else:
            message = "AIStation 镜像接口暂不可用，未取到数据。"
            missing = ["images_unavailable"]

    q = str(params.get("q") or "").casefold()
    if q:
        items = [
            r
            for r in items
            if q in f"{r.get('name')}{r.get('description')}".casefold()
        ]
    paged = slice_page(items, page=params.get("page", 1), page_size=params.get("page_size", 20))
    paged["message"] = message
    paged["truncated"] = truncated
    return build_result_meta(paged, "aistation", scope="authorized", missing=missing)


def _can_view_job(user: User, job: dict[str, Any]) -> bool:
    """详情直查不能绕过列表的归属范围；仅超管可跨人查看。"""
    if user.role_code == "super_admin":
        return True
    owners = {
        str(user.employee_no or "").strip(),
        str(user.name or "").strip(),
        str(user.id),
    }
    owners.discard("")
    owner = str(job.get("owner") or job.get("ownerName") or "").strip()
    return bool(owner) and owner in owners


async def fetch_compute_job_detail(
    *,
    session: AsyncSession,
    user: User,
    job_id: str,
    params: dict[str, Any],
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    is_super = user.role_code == "super_admin"
    emp = (user.employee_no or "").strip()
    if not is_super and not emp:
        raise HTTPException(400, "当前账号缺少工号，无法查看算力任务详情。")
    account = None if is_super else emp

    client = await make_aistation_client(
        session, settings=settings, redis_helper=redis_helper, bypass_cache=bypass_cache
    )
    try:
        jobs_batch = await _fetch_all_jobs(client, account=account)
        jobs = jobs_batch.items
    except AIStationError as exc:
        raise HTTPException(503, f"AIStation 任务查询不可用：{exc}") from exc

    kind_param = str(params.get("kind") or "")
    kind_label = COMPUTE_KINDS.get(kind_param, kind_param)
    if kind_label:
        row = next(
            (j for j in jobs if str(j.get("id")) == str(job_id) and j["kind"] == kind_label),
            None,
        )
        if row is None and any(str(j.get("id")) == str(job_id) for j in jobs):
            raise HTTPException(400, "任务类型与所查询任务不一致。")
    else:
        row = next((j for j in jobs if str(j.get("id")) == str(job_id)), None)

    detail: dict[str, Any] | None = None
    if row is None or row["kind"] == "训练作业":
        try:
            detail = await client.job_detail(job_id)
        except AIStationError:
            detail = None

    if row is not None and detail:
        norm = normalize_job_row("训练作业", {**detail, "id": job_id})
        norm.pop("_sort_ts", None)
        row = {**row, **{k: v for k, v in norm.items() if v not in (None, "", "-")}}
    elif row is None and detail:
        norm = normalize_job_row("训练作业", {**detail, "id": job_id})
        norm.pop("_sort_ts", None)
        # 服务账号可按 ID 查到任意任务，普通用户必须满足归属校验，否则统一 404。
        if not _can_view_job(user, norm):
            raise HTTPException(404, "任务不存在或不可访问。")
        if kind_label and kind_label != norm["kind"]:
            raise HTTPException(400, "任务类型与所查询任务不一致。")
        row = norm

    if row is None:
        raise HTTPException(404, "任务不存在或不可访问。")

    return build_result_meta({"job": row, "source": "AIStation"}, "aistation", scope="authorized")


async def fetch_compute_job_section(
    *,
    session: AsyncSession,
    user: User,
    job_id: str,
    section: str,
    params: dict[str, Any],
    settings: Settings,
    redis_helper: RedisHelper,
) -> dict[str, Any]:
    detail_res = await fetch_compute_job_detail(
        session=session,
        user=user,
        job_id=job_id,
        params=params,
        settings=settings,
        redis_helper=redis_helper,
    )
    job = detail_res["job"]
    if job["kind"] != "训练作业":
        return build_result_meta(
            {
                "items": [],
                "total": None,
                "state": "not_connected",
                "message": f"仅训练作业支持实时容器实例与日志查询，当前任务类型为{job['kind']}。",
            },
            "aistation",
            missing=[section],
        )

    client = await make_aistation_client(session, settings=settings, redis_helper=redis_helper)
    if section == "logs":
        try:
            text, total = await client.job_logs(job_id)
        except AIStationError:
            return build_result_meta(
                {
                    "items": [],
                    "total": None,
                    "state": "not_connected",
                    "message": "AIStation 日志接口不可用。",
                },
                "aistation",
                missing=[section],
            )
        return build_result_meta(
            {
                "items": [text] if text else [],
                "total": total,
                "truncated": total > len(text),
                "state": "ready",
                "message": "数据来自 AIStation 实时日志。" if text else "该任务暂无日志。",
            },
            "aistation",
        )

    if section == "pods":
        try:
            raw_pods = await client.job_pods(job_id)
        except AIStationError:
            return build_result_meta(
                {
                    "items": [],
                    "total": None,
                    "state": "not_connected",
                    "message": "AIStation 容器实例接口不可用。",
                },
                "aistation",
                missing=[section],
            )
        pod_items = [
            {
                "podName": p.get("podName") or "",
                "state": p.get("podStatus") or "",
                "node": p.get("nodeName") or "",
                "gpuIds": p.get("gpuIds") or "",
                "memory": p.get("memory"),
            }
            for p in raw_pods.get("data") or []
            if isinstance(p, dict)
        ]
        return build_result_meta(
            {
                "items": pod_items,
                "total": raw_pods.get("total"),
                "state": "ready",
                "message": "数据来自 AIStation 实时接口。",
            },
            "aistation",
        )

    return build_result_meta(
        {
            "items": [],
            "total": None,
            "metrics": None,
            "state": "not_connected",
            "message": "性能采样需要 Pod 级采样参数，尚未接入。",
        },
        "aistation",
        missing=[section],
    )


def _parse_personal_time_range(
    params: dict[str, Any],
    default_days: int,
) -> tuple[int, int | None, int | None, str]:
    start_text = str(params.get("from") or "").strip()
    end_text = str(params.get("to") or "").strip()
    if not start_text and not end_text:
        return default_days, None, None, f"近{default_days}天"
    if not start_text or not end_text:
        raise HTTPException(400, "自定义时间范围必须同时提供 from 和 to。")
    try:
        start_date = date.fromisoformat(start_text)
        end_date = date.fromisoformat(end_text)
    except ValueError as exc:
        raise HTTPException(400, "时间范围必须是 YYYY-MM-DD。") from exc
    if start_date > end_date:
        raise HTTPException(400, "开始日期不能晚于结束日期。")
    if (end_date - start_date).days > 366:
        raise HTTPException(400, "时间范围不能超过 366 天。")
    days = (end_date - start_date).days + 1
    start_ms = int(
        datetime.combine(start_date, dt_time.min, tzinfo=UTC).timestamp() * 1000
    )
    end_ms = (
        int(
            datetime.combine(
                end_date + timedelta(days=1), dt_time.min, tzinfo=UTC
            ).timestamp()
            * 1000
        )
        - 1
    )
    return days, start_ms, end_ms, f"{start_text} 至 {end_text}"


async def fetch_personal_aistation(
    *,
    session: AsyncSession,
    user: User,
    params: dict[str, Any],
    days: int,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> dict[str, Any]:
    is_super = user.role_code == "super_admin"
    emp = (user.employee_no or "").strip()
    if not is_super and not emp:
        raise HTTPException(400, "当前账号缺少工号，无法按本人范围查询 AIStation。")
    try:
        limit = max(1, min(20, int(params.get("limit") or 20)))
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "limit 必须是整数。") from exc

    resolved_days, start_ms, end_ms, period_label = _parse_personal_time_range(params, days)
    scope = "platform" if is_super else "self"
    account = None if is_super else emp
    uid_str = str(user.id)
    client = await make_aistation_client(
        session, settings=settings, redis_helper=redis_helper, bypass_cache=bypass_cache
    )
    try:
        if not is_super:
            ai_uid = await client.resolve_user_id(emp)
            if not ai_uid:
                usage: dict[str, Any] = {
                    "gpuHour": None,
                    "cpuHour": None,
                    "period": period_label,
                    "state": "not_connected",
                }
                return build_result_meta(
                    {
                        "counts": {
                            "training": None,
                            "development": None,
                            "workflow": None,
                            "inference": None,
                        },
                        "usage": usage,
                        "recent_records": [],
                        "limit": limit,
                        "message": f"AIStation 未找到工号 {emp} 对应的用户（可能未在该平台开户）。",
                        "frontend": {"aistation": {"self_usage": {uid_str: usage}}},
                    },
                    "aistation",
                    scope="self",
                    missing=["usage", "training", "development", "workflow", "inference"],
                )

        jobs_batch = await _fetch_all_jobs(client, account=account)
        jobs, counts = jobs_batch.items, jobs_batch.counts
        cost_rows, meter_truncated = await _fetch_metering_rows(
            client,
            days=resolved_days,
            account=account,
            start_ms=start_ms,
            end_ms=end_ms,
        )
        missing_pa = ["inference"] + [f"jobs.{s}" for s in jobs_batch.failed_sources]
        if jobs_batch.truncated:
            missing_pa.append("jobs_truncated")
        if meter_truncated:
            missing_pa.append("usage_truncated")
        usage = {
            "gpuHour": sum(_num(r.get("gpuHour")) for r in cost_rows),
            "cpuHour": sum(_num(r.get("cpuHour")) for r in cost_rows),
            "period": period_label,
            "state": "ready" if cost_rows else "empty",
        }
        return build_result_meta(
            {
                "counts": {**counts, "inference": None},
                "usage": usage,
                "recent_records": jobs[:limit],
                "limit": limit,
                "truncated": jobs_batch.truncated or meter_truncated,
                "message": (
                    "数据来自 AIStation 实时接口（全平台）。"
                    if is_super
                    else "数据来自 AIStation 实时接口（管理员代查，按工号过滤）。"
                ),
                "frontend": {"aistation": {"self_usage": {uid_str: usage}}},
            },
            "aistation",
            scope=scope,
            missing=missing_pa,
        )
    except AIStationError as exc:
        usage = {
            "gpuHour": None,
            "cpuHour": None,
            "period": period_label,
            "state": "not_connected",
        }
        return build_result_meta(
            {
                "counts": {
                    "training": None,
                    "development": None,
                    "workflow": None,
                    "inference": None,
                },
                "usage": usage,
                "recent_records": [],
                "limit": limit,
                "message": f"AIStation 未连接：{exc}",
                "frontend": {"aistation": {"self_usage": {uid_str: usage}}},
            },
            "aistation",
            scope=scope,
            missing=["usage", "training", "development", "workflow", "inference"],
        )
