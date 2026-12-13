"""异步上游客户端基座：连接池超时、可选 CA 证书、短时熔断、按人/范围隔离缓存与有界重试。"""

from __future__ import annotations

import asyncio
import ssl
import time as monotonic_time
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime, time, timedelta
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import orjson
import structlog
from fastapi import HTTPException
from redis.exceptions import RedisError
from tenacity import RetryCallState, retry, retry_if_exception_type, stop_after_attempt, wait_fixed

from portal.core.config import Settings, normalize_origin
from portal.core.crypto import sha256_hex
from portal.core.redis import RedisHelper
from portal.database import CST
from portal.schemas.common import UpstreamSection

DEFAULT_CONNECT_TIMEOUT = 5.0
DEFAULT_READ_TIMEOUT = 10.0
SLOW_UPSTREAM_MS = 2000.0

_logger = structlog.get_logger("portal.integrations")

_shared_clients: dict[bool | int, httpx.AsyncClient] = {}
_shared_enabled = False
_ssl_contexts: dict[str, ssl.SSLContext] = {}


def cst_now_iso() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def period_window(
    days: int = 30,
    *,
    from_date: str = "",
    to_date: str = "",
) -> tuple[dict[str, int], dict[str, str]]:
    """计算基于东八区自然日的起止 Unix 时间戳与日期标签。"""
    try:
        end = date.fromisoformat(to_date) if to_date else datetime.now(CST).date()
        start = date.fromisoformat(from_date) if from_date else end - timedelta(days=days - 1)
    except ValueError as exc:
        raise HTTPException(400, "日期必须使用YYYY-MM-DD格式。") from exc
    if start > end:
        raise HTTPException(400, "开始日期不能晚于结束日期。")
    return (
        {
            "start_timestamp": int(datetime.combine(start, time(), CST).timestamp()),
            "end_timestamp": int(
                datetime.combine(end + timedelta(days=1), time(), CST).timestamp()
            ),
        },
        {"from": str(start), "to": str(end)},
    )


def build_meta(
    system: str,
    *,
    scope: str = "self",
    missing: Sequence[str] | None = None,
    as_of: str | None = None,
    state: str | None = None,
    data_origin: str = "api",
    storage: str = "upstream",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构建统一响应元信息字典，直接传递给响应封套的 meta 字段。"""
    missing_list = list(missing or ())
    meta: dict[str, Any] = {
        "data_origin": data_origin,
        "storage": storage,
        "scope": scope,
        "state": state or ("partial" if missing_list else "ready"),
        "sources": [system],
        "missing_fields": missing_list,
        "as_of": as_of or cst_now_iso(),
    }
    if extra:
        meta.update(extra)
    return meta


def make_missing_section(message: str, fields: Sequence[str] | None = None) -> dict[str, Any]:
    return {
        "items": [],
        "total": None,
        "state": "not_connected",
        "scope": "self",
        "message": message,
        "missing_fields": list(fields or ()),
    }


def extract_source_items(value: Any, *, upstream_name: str = "源平台") -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("items", "data"):
            inner = value.get(key)
            if isinstance(inner, list):
                return inner
    raise HTTPException(502, f"{upstream_name}列表结构与已知协议不一致。")


async def collect_sections(queries: dict[str, Awaitable[Any]]) -> dict[str, UpstreamSection]:
    """并发收集上游分块请求结果，异常分块自动降级为 failed / forbidden。"""
    names = list(queries)
    values = await asyncio.gather(*queries.values(), return_exceptions=True)
    sections: dict[str, UpstreamSection] = {}
    stamp = cst_now_iso()
    for key, val in zip(names, values, strict=True):
        if isinstance(val, HTTPException):
            _logger.warning(
                "upstream_section_degraded",
                section=key,
                status_code=val.status_code,
                detail=str(val.detail),
            )
            sections[key] = UpstreamSection(
                state="forbidden" if val.status_code in (401, 403) else "failed",
                data=None,
                message=str(val.detail),
                status=val.status_code,
                as_of=stamp,
            )
        elif isinstance(val, BaseException):
            _logger.warning(
                "upstream_section_degraded",
                section=key,
                status_code=502,
                detail=str(val),
            )
            sections[key] = UpstreamSection(
                state="failed",
                data=None,
                message=str(val),
                status=502,
                as_of=stamp,
            )
        else:
            sections[key] = UpstreamSection(state="ready", data=val, as_of=stamp)
    return sections


def validate_base_url(
    base_url: str,
    *,
    system: str,
    require_https: bool = False,
) -> str:
    cleaned = base_url.strip().rstrip("/")
    if not cleaned:
        raise HTTPException(503, f"{system} 基础地址尚未配置。")
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError as exc:
        raise HTTPException(503, f"{system} 基础地址格式不正确。") from exc
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise HTTPException(503, f"{system} 基础地址必须是不含凭据的 HTTP/HTTPS 地址。")
    if require_https and parsed.scheme != "https":
        raise HTTPException(503, f"{system} 必须使用 HTTPS 及可信 CA。")
    return cleaned


def resolve_ssl_verify(
    *,
    verify: bool = True,
    ca_file: str = "",
) -> bool | ssl.SSLContext:
    if not verify:
        return False
    cleaned_ca = ca_file.strip()
    if cleaned_ca:
        path = Path(cleaned_ca)
        if not path.is_file():
            raise HTTPException(503, f"配置的上游 CA 证书文件不存在：{cleaned_ca}")
        context = _ssl_contexts.get(cleaned_ca)
        if context is None:
            context = ssl.create_default_context(cafile=str(path))
            _ssl_contexts[cleaned_ca] = context
        return context
    return True


def init_http_client() -> None:
    """启用进程级共享连接池（由应用 lifespan 调用；未启用时保持每次独立客户端）。"""
    global _shared_enabled
    _shared_enabled = True


async def close_http_client() -> None:
    """关闭进程级共享连接池。"""
    global _shared_enabled
    for client in _shared_clients.values():
        await client.aclose()
    _shared_clients.clear()
    _shared_enabled = False


class _RejectAllCookiesPolicy(DefaultCookiePolicy):
    """禁止共享 httpx.AsyncClient 持久化任何上游 Set-Cookie，避免跨请求身份串用。"""

    def set_ok(self, cookie: Any, request: Any) -> bool:
        return False


def _shared_client(verify: bool | ssl.SSLContext) -> httpx.AsyncClient:
    key: bool | int = verify if isinstance(verify, bool) else id(verify)
    client = _shared_clients.get(key)
    if client is None:
        client = httpx.AsyncClient(
            verify=verify,
            follow_redirects=False,
            cookies=CookieJar(policy=_RejectAllCookiesPolicy()),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
        )
        _shared_clients[key] = client
    return client


async def auth_http_request(
    http_client: httpx.AsyncClient | None,
    method: str,
    url: str,
    *,
    timeout_seconds: float,
    **kwargs: Any,
) -> httpx.Response:
    """认证请求只复用连接池，保留注入客户端的配置，不追加平台 GET 重试。"""
    if http_client is not None:
        return await http_client.request(method, url, **kwargs)
    if _shared_enabled:
        return await _shared_client(True).request(method, url, timeout=timeout_seconds, **kwargs)
    async with httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=False) as client:
        return await client.request(method, url, **kwargs)


def _merge_cookie_header(
    headers: dict[str, str] | None,
    cookies: dict[str, str] | None,
) -> dict[str, str] | None:
    if not cookies:
        return headers
    merged = dict(headers or {})
    cookie_parts = [f"{k}={v}" for k, v in cookies.items()]
    existing_key = next((k for k in merged if k.lower() == "cookie"), None)
    if existing_key is not None and merged[existing_key].strip():
        merged[existing_key] = f"{merged[existing_key].rstrip('; ')}; {'; '.join(cookie_parts)}"
    else:
        merged[existing_key or "Cookie"] = "; ".join(cookie_parts)
    return merged


async def async_http_request(
    *,
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
    verify: bool | ssl.SSLContext = True,
    timeout_seconds: float = DEFAULT_READ_TIMEOUT,
    cookies: dict[str, str] | None = None,
) -> httpx.Response:
    """发起上游请求（禁止重定向，避免 Authorization 外泄）；复用连接池但不持久化 Cookie。"""
    request_kwargs: dict[str, Any] = {
        "method": method,
        "url": url,
        "headers": _merge_cookie_header(headers, cookies),
        "params": params,
        "json": json_body,
        "timeout": httpx.Timeout(timeout_seconds, connect=DEFAULT_CONNECT_TIMEOUT),
    }

    parsed = urlsplit(url)
    upstream_host = parsed.netloc
    upstream_path = parsed.path or "/"
    method_upper = method.upper()

    async def _do_once() -> httpx.Response:
        started = monotonic_time.perf_counter()
        try:
            if _shared_enabled:
                resp = await _shared_client(verify).request(**request_kwargs)
            else:
                async with httpx.AsyncClient(
                    verify=verify,
                    follow_redirects=False,
                    cookies=CookieJar(policy=_RejectAllCookiesPolicy()),
                    timeout=httpx.Timeout(timeout_seconds, connect=DEFAULT_CONNECT_TIMEOUT),
                ) as client:
                    resp = await client.request(**request_kwargs)
        except httpx.HTTPError as exc:
            duration_ms = round((monotonic_time.perf_counter() - started) * 1000, 1)
            _logger.warning(
                "upstream_request_error",
                upstream_method=method_upper,
                upstream_host=upstream_host,
                upstream_path=upstream_path,
                duration_ms=duration_ms,
                error=type(exc).__name__,
            )
            raise
        duration_ms = round((monotonic_time.perf_counter() - started) * 1000, 1)
        if resp.status_code >= 400 or duration_ms >= SLOW_UPSTREAM_MS:
            _logger.warning(
                "upstream_request",
                upstream_method=method_upper,
                upstream_host=upstream_host,
                upstream_path=upstream_path,
                upstream_status=resp.status_code,
                duration_ms=duration_ms,
            )
        else:
            _logger.debug(
                "upstream_request",
                upstream_method=method_upper,
                upstream_host=upstream_host,
                upstream_path=upstream_path,
                upstream_status=resp.status_code,
                duration_ms=duration_ms,
            )
        return resp

    def _log_retry(state: RetryCallState) -> None:
        exc = state.outcome.exception() if state.outcome else None
        _logger.warning(
            "upstream_request_retry",
            upstream_method=method_upper,
            upstream_host=upstream_host,
            upstream_path=upstream_path,
            attempt=state.attempt_number,
            error=type(exc).__name__ if exc else "unknown",
        )

    if method_upper == "GET":
        @retry(
            stop=stop_after_attempt(2),
            wait=wait_fixed(0.2),
            retry=retry_if_exception_type(
                (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout)
            ),
            before_sleep=_log_retry,
            reraise=True,
        )
        async def _get_with_retry() -> httpx.Response:
            return await _do_once()

        return await _get_with_retry()

    return await _do_once()


class ScopedUpstreamCache:
    """按 system + scope 强隔离的 Redis 缓存、singleflight 回源与熔断器封装。"""

    LOCK_TTL_SECONDS = 30
    LOCK_WAIT_SECONDS = 5.0

    def __init__(self, redis_helper: RedisHelper, settings: Settings) -> None:
        self.redis = redis_helper
        self.settings = settings

    @staticmethod
    def build_key(
        system: str,
        scope: str,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> str:
        query_norm = urlencode(sorted((str(k), str(v)) for k, v in (params or {}).items()))
        raw = f"{path}?{query_norm}"
        digest = sha256_hex(raw)[:24]
        return f"portal:cache:{system}:{scope}:{digest}"

    async def _read_cache(self, key: str) -> Any | None:
        try:
            return await self.redis.get_json(key)
        except RedisError as exc:
            _logger.warning("upstream_cache_read_error", cache_key=key, error=str(exc))
            return None

    async def get_or_fetch(
        self,
        *,
        system: str,
        scope: str,
        path: str,
        params: dict[str, Any] | None,
        ttl_seconds: int,
        bypass_cache: bool,
        fetcher: Callable[[], Awaitable[Any]],
        circuit_breaker: bool = True,
    ) -> Any:
        key = self.build_key(system, scope, path, params)
        if not bypass_cache:
            cached = await self._read_cache(key)
            if cached is not None:
                _logger.debug("upstream_cache_hit", system=system, scope=scope)
                return cached

        async def _fetch_and_store() -> Any:
            if circuit_breaker and await self.redis.is_breaker_open(system):
                _logger.warning("upstream_breaker_open", system=system)
                raise HTTPException(
                    503, f"{system} 服务近期连续故障，已临时熔断降级，请稍后重试。"
                )
            try:
                value = await fetcher()
            except HTTPException as exc:
                if circuit_breaker and exc.status_code in (502, 503, 504):
                    opened = await self.redis.record_upstream_failure(system)
                    _logger.warning(
                        "upstream_failure_recorded",
                        system=system,
                        status_code=exc.status_code,
                        breaker_opened=opened,
                    )
                raise
            if circuit_breaker:
                await self.redis.reset_breaker(system)
            if ttl_seconds > 0:
                try:
                    await self.redis.set_json(key, value, ttl_seconds=ttl_seconds)
                except (RedisError, TypeError, orjson.JSONEncodeError) as exc:
                    _logger.warning(
                        "upstream_cache_write_error",
                        system=system,
                        error=type(exc).__name__,
                    )
            return value

        try:
            async with self.redis.distributed_lock(
                f"portal:lock:{key}",
                ttl_seconds=self.LOCK_TTL_SECONDS,
                wait_timeout=self.LOCK_WAIT_SECONDS,
            ) as acquired:
                if bypass_cache and acquired:
                    try:
                        await self.redis.delete(key)
                    except RedisError:
                        pass
                cached = await self._read_cache(key)
                if cached is not None:
                    return cached
                return await _fetch_and_store()
        except RedisError as exc:
            _logger.warning("upstream_lock_redis_fallback", system=system, error=str(exc))
            return await _fetch_and_store()


class IntegrationUnavailableError(RuntimeError):
    """上游集成接口未配置或调用失败（由调用方决定降级语义）。"""


ALLOWED_INTEGRATION_SCOPES = frozenset({"", "authorized", "self", "platform"})


async def fetch_integration_json(
    *,
    system: str,
    base_url: str,
    token: str,
    path: str,
    params: dict[str, Any] | None,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """以 Bearer 令牌读取上游 `/integration/v1/*` JSON；失败统一抛集成不可用错误。"""
    cleaned_token = token.strip()
    if not base_url.strip() or not cleaned_token:
        raise IntegrationUnavailableError("集成令牌未配置。")
    cleaned_base = validate_base_url(base_url, system=system)
    origin = normalize_origin(cleaned_base)
    if not origin or origin not in settings.allowed_origins_for(system):
        raise IntegrationUnavailableError("集成目标地址不在部署允许的凭据接收范围内。")
    cache = ScopedUpstreamCache(redis_helper, settings)
    headers = {
        **(extra_headers or {}),
        "Authorization": f"Bearer {cleaned_token}",
        "Accept": "application/json",
    }

    async def _do_fetch() -> dict[str, Any]:
        try:
            resp = await async_http_request(
                method="GET",
                url=f"{cleaned_base}{path}",
                headers=headers,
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
            system=system,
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


def resolve_integration_scope(user: Any, raw_scope: str | None) -> str:
    """校验并返回概览/目录查询范围：非管理员禁传 platform；super_admin 缺省查全站。"""
    scope = (raw_scope or "").strip()
    if scope not in ALLOWED_INTEGRATION_SCOPES:
        raise HTTPException(400, "查询范围参数不正确。")
    role_code = getattr(user, "role_code", "")
    if scope == "platform" and role_code not in ("admin", "super_admin"):
        raise HTTPException(403, "仅管理员可以执行此操作。")
    if role_code == "super_admin" and not scope:
        return "platform"
    return "platform" if scope == "platform" else "authorized"


def cst_date_window(
    days: int, *, end_day: date | None = None
) -> tuple[str, str, list[str]]:
    """生成含末日在内的近 `days` 个东八区自然日区间 `(start_iso, end_iso, date_strs)`。"""
    end = end_day or datetime.now(CST).date()
    start = end - timedelta(days=days - 1)
    dates = [(end - timedelta(days=i)).isoformat() for i in reversed(range(days))]
    return start.isoformat(), end.isoformat(), dates


def scope_query(*, scope: str, employee_no: str | None) -> dict[str, str] | None:
    """按范围生成上游查询参数：平台范围传 `scope=platform`，本人范围传 `user=院工号`。"""
    if scope == "platform":
        return {"scope": "platform"}
    code = (employee_no or "").strip()
    return {"user": code} if code else None


def needs_employee_no(*, scope: str, employee_no: str | None) -> bool:
    """本人范围缺少工号时为 True，调用方应返回 `missing_employee_no` 而非冒充上游故障。"""
    return scope != "platform" and not (employee_no or "").strip()


def scope_label(scope: str) -> str:
    """把请求范围映射为响应 meta.scope 的取值。"""
    return "platform" if scope == "platform" else "authorized"


def upstream_day(value: Any) -> str:
    """取上游时间戳的日期部分（`YYYY-MM-DD`），无效输入返回空串。"""
    text = str(value or "").strip()
    return text[:10] if len(text) >= 10 else ""


TASK_DONE_STATES = frozenset({"succeeded", "completed", "success", "done", "finished"})


def task_state(*, completed_at: Any, status: str) -> str:
    """上游任务状态归一为门户展示态：有完成时间或终态状态视为已完成。"""
    if completed_at or status in TASK_DONE_STATES:
        return "已完成"
    return "待处理"


def format_upstream_minute(value: Any) -> str:
    """把上游 ISO 时间（可能带 +08:00 或 Z）归一为 `YYYY-MM-DD HH:MM`。"""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return text[:16].replace("T", " ")
    if moment.tzinfo is not None:
        moment = moment.astimezone(CST)
    return moment.strftime("%Y-%m-%d %H:%M")


async def fetch_integration_pages(
    *,
    system: str,
    base_url: str,
    token: str,
    path: str,
    params: dict[str, Any] | None,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
    extra_headers: dict[str, str] | None = None,
    page_size: int = 100,
    max_pages: int = 5,
) -> dict[str, Any]:
    """按上游 `next_cursor` 续页拉取列表，返回合并后的 `items` 与上游 `total`。"""
    collected: list[dict[str, Any]] = []
    cursor: str | None = None
    upstream_total: int | None = None
    truncated = False
    for index in range(max_pages):
        query = {**(params or {}), "limit": page_size}
        if cursor:
            query["cursor"] = cursor
        page = await fetch_integration_json(
            system=system,
            base_url=base_url,
            token=token,
            path=path,
            params=query,
            settings=settings,
            redis_helper=redis_helper,
            bypass_cache=bypass_cache,
            extra_headers=extra_headers,
        )
        batch = [row for row in (page.get("items") or []) if isinstance(row, dict)]
        collected.extend(batch)
        if isinstance(page.get("total"), int):
            upstream_total = page["total"]
        next_cursor = page.get("next_cursor")
        if not batch or not next_cursor:
            break
        cursor = str(next_cursor)
        if index == max_pages - 1:
            truncated = True

    return {
        "items": collected,
        "total": upstream_total if upstream_total is not None else len(collected),
        "truncated": truncated,
    }
