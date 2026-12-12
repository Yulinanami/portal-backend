"""异步 AIStation 北向客户端（Redis 共享加密 SM2 Token + 可配 CA 证书 + 全量续页）。"""

from __future__ import annotations

import ssl
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import HTTPException

from portal.core.config import Settings, normalize_origin
from portal.core.crypto import TokenCipher, sha256_hex
from portal.core.db import CST
from portal.core.redis import RedisHelper
from portal.integrations.aistation.sm2 import AIStationError, sm2_encrypt_hex
from portal.integrations.base import (
    ScopedUpstreamCache,
    async_http_request,
    resolve_ssl_verify,
    validate_base_url,
)

MAX_PAGINATION_PAGES = 50


def utc_api_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def fmt_epoch_ms(value: Any) -> str:
    try:
        ms = int(value)
        return datetime.fromtimestamp(ms / 1000.0, CST).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return ""


def parse_sort_epoch(value: Any) -> float:
    """将毫秒时间戳或 ISO 日期字符串统一转为 UTC 纪元秒用于跨类型排序。"""
    if isinstance(value, (int, float)):
        return value / 1000.0 if value > 1e11 else float(value)
    if isinstance(value, str) and value.strip():
        try:
            moment = datetime.fromisoformat(value.strip())
        except ValueError:
            return 0.0
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=CST)
        return moment.timestamp()
    return 0.0


class AsyncAIStationClient:
    """异步 AIStation 客户端：支持多 Worker Redis 共享 Token 与自定义 CA 验证。"""

    def __init__(
        self,
        *,
        portal_base: str,
        settings: Settings,
        redis_helper: RedisHelper,
        bypass_cache: bool = False,
    ) -> None:
        self.portal_base = validate_base_url(portal_base, system="aistation")
        self.api_base = validate_base_url(settings.aistation_api_base, system="aistation")
        self.account = settings.aistation_svc_user.strip()
        self.password = settings.aistation_svc_password
        self.settings = settings
        self.redis = redis_helper
        self.cache = ScopedUpstreamCache(redis_helper, settings)
        self.cipher = TokenCipher(settings.portal_secret_key)
        self.bypass_cache = bypass_cache
        self.verify: bool | ssl.SSLContext = resolve_ssl_verify(
            verify=settings.aistation_tls_verify,
            ca_file=settings.aistation_ca_file,
        )

    def _token_cache_key(self) -> str:
        ident = f"{self.portal_base}|{self.account}"
        return f"portal:upstream_sess:aistation:{sha256_hex(ident)[:16]}"

    async def _raw_http(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> dict[str, Any]:
        hdrs = {"Accept": "application/json", **(headers or {})}
        try:
            resp = await async_http_request(
                method=method,
                url=url,
                headers=hdrs,
                params=params,
                json_body=json_body,
                verify=self.verify,
                timeout_seconds=15.0,
            )
        except httpx.TimeoutException as exc:
            raise AIStationError("AIStation 请求超时。", status_code=504) from exc
        except httpx.HTTPError as exc:
            raise AIStationError(f"AIStation 连接或证书校验失败：{exc}", status_code=502) from exc

        if resp.status_code >= 400:
            snippet = resp.text[:200]
            raise AIStationError(
                f"HTTP {resp.status_code}: {snippet}",
                status_code=403 if resp.status_code == 403 else 502,
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise AIStationError("AIStation 未返回有效 JSON。", status_code=502) from exc
        if not isinstance(payload, dict):
            raise AIStationError("AIStation 返回结构异常。", status_code=502)
        return payload

    async def get_token(self, *, force_refresh: bool = False) -> str:
        if not self.account or not self.password:
            raise AIStationError(
                "未配置 AISTATION_SVC_USER / AISTATION_SVC_PASSWORD。", status_code=503
            )
        origin = normalize_origin(self.portal_base)
        if not origin or origin not in self.settings.allowed_origins_for("compute"):
            raise AIStationError(
                "算力平台登录地址不在部署允许的凭据接收范围内，已拒绝发送服务账号凭据。",
                status_code=503,
            )

        tok_key = self._token_cache_key()
        if not force_refresh:
            enc = await self.redis.client.get(tok_key)
            if enc:
                try:
                    cached = self.cipher.decrypt_json(str(enc))
                    if isinstance(cached, dict) and cached.get("token"):
                        return str(cached["token"])
                except ValueError:
                    pass

        lock_key = f"portal:lock:aistation:{sha256_hex(self.portal_base)[:16]}"
        async with self.redis.distributed_lock(lock_key, ttl_seconds=20):
            if not force_refresh:
                enc = await self.redis.client.get(tok_key)
                if enc:
                    try:
                        cached = self.cipher.decrypt_json(str(enc))
                        if isinstance(cached, dict) and cached.get("token"):
                            return str(cached["token"])
                    except ValueError:
                        pass

            sec_res = await self._raw_http(f"{self.portal_base}/api/idam/v1/security/secret")
            pub_key = str(sec_res.get("resData") or "").strip()
            login_payload = {
                "account": sm2_encrypt_hex(pub_key, self.account),
                "password": sm2_encrypt_hex(pub_key, self.password),
            }
            login_res = await self._raw_http(
                f"{self.portal_base}/api/idam/v1/login",
                method="POST",
                json_body=login_payload,
            )
            if not login_res.get("flag"):
                raise AIStationError(
                    f"登录失败：{login_res.get('errCode')} {login_res.get('errMessage')}",
                    status_code=503,
                )
            token = str((login_res.get("resData") or {}).get("token") or "")
            if not token:
                raise AIStationError("登录成功但未返回 token。", status_code=502)

            await self.redis.client.set(
                tok_key,
                self.cipher.encrypt_json({"token": token}),
                ex=11 * 3600,
            )
            return token

    async def api(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        retry: bool = True,
    ) -> Any:
        url = f"{self.api_base}{path}"
        token = await self.get_token(force_refresh=False)
        headers = {"Authorization": token, "X-Api-Date": utc_api_stamp()}
        method = "POST" if json_body is not None else "GET"
        payload = await self._raw_http(
            url, method=method, headers=headers, params=params, json_body=json_body
        )
        if not payload.get("flag"):
            code = str(payload.get("errCode") or "")
            if retry and any(k in code for k in ("TOKEN", "AUTH", "LOGIN")):
                token = await self.get_token(force_refresh=True)
                headers = {"Authorization": token, "X-Api-Date": utc_api_stamp()}
                payload = await self._raw_http(
                    url, method=method, headers=headers, params=params, json_body=json_body
                )
                if payload.get("flag"):
                    return payload.get("resData")
                code = str(payload.get("errCode") or "")
            raise AIStationError(f"{code or 'UNKNOWN'}: {payload.get('errMessage')}")
        return payload.get("resData")

    async def cached_api(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        scope: str = "platform",
    ) -> Any:
        async def _run() -> Any:
            try:
                return await self.api(path, params=params, json_body=json_body)
            except AIStationError as exc:
                raise HTTPException(exc.status_code, str(exc)) from exc

        try:
            cache_params = params if json_body is None else {**(params or {}), "_body": json_body}
            return await self.cache.get_or_fetch(
                system="aistation",
                scope=scope,
                path=path,
                params=cache_params,
                ttl_seconds=self.settings.upstream_cache_seconds,
                bypass_cache=self.bypass_cache,
                fetcher=_run,
            )
        except HTTPException as exc:
            raise AIStationError(str(exc.detail), status_code=exc.status_code) from exc

    async def fetch_all_pages(
        self,
        path: str,
        *,
        base_params: dict[str, Any] | None = None,
        page_size: int = 100,
        scope: str = "platform",
        post_body_mode: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        """完整翻页拉取列表，返回 `(items, truncated)`（修复 F08/F09 首屏截断）。"""
        collected: list[dict[str, Any]] = []
        truncated = False
        for page in range(1, MAX_PAGINATION_PAGES + 1):
            if post_body_mode:
                res = await self.cached_api(
                    path,
                    json_body={**(base_params or {}), "page": page, "pagesize": page_size},
                    scope=scope,
                )
            else:
                res = await self.cached_api(
                    path,
                    params={**(base_params or {}), "page": page, "pageSize": page_size},
                    scope=scope,
                )
            batch = (res or {}).get("data") if isinstance(res, dict) else res
            if not isinstance(batch, list) or not batch:
                break
            collected.extend(r for r in batch if isinstance(r, dict))
            total = res.get("total") if isinstance(res, dict) else None
            # 上游可能把实际每页条数压小：有 total 时以累计条数为准，无 total 时再以不足一页兜底。
            if isinstance(total, int):
                if len(collected) >= total:
                    break
            elif len(batch) < page_size:
                break
            if page == MAX_PAGINATION_PAGES:
                truncated = True
        return collected, truncated

    async def resolve_user_id(self, account: str) -> Any | None:
        cleaned = account.strip()
        if not cleaned:
            return None
        res = await self.cached_api(
            "/northbound/v1/user",
            params={"account": cleaned, "page": 1, "pageSize": 50},
            scope=f"uid:{cleaned}",
        )
        for row in (res or {}).get("data") or []:
            if isinstance(row, dict) and str(row.get("account")) == cleaned:
                return row.get("userId")
        return None

    async def job_detail(self, job_id: str) -> dict[str, Any] | None:
        for path in ("/iresource/v1/train/unterminated-job", "/iresource/v1/train/terminated-job"):
            try:
                val = await self.api(path, params={"id": job_id})
                if isinstance(val, dict) and val:
                    return val
            except AIStationError:
                continue
        return None

    async def job_logs(
        self, job_id: str, *, offset_from: int = 0, offset_to: int = 20000
    ) -> tuple[str, int]:
        safe_id = quote(str(job_id), safe="")
        val = (
            await self.api(
                f"/iresource/v1/train/{safe_id}/read-log",
                params={"offsetFrom": offset_from, "offsetTo": offset_to},
            )
            or {}
        )
        return str(val.get("logs") or ""), int(val.get("total") or 0)

    async def job_pods(self, job_id: str, *, page: int = 1, page_size: int = 50) -> dict[str, Any]:
        return dict(
            await self.api(
                "/iresource/v1/train/job-pod-instance",
                params={"id": job_id, "page": page, "pageSize": page_size},
            )
            or {}
        )
