"""NewAPI 异步服务适配：令牌加密存储、缓存隔离、目录、密钥与驾驶舱。"""

from __future__ import annotations

import copy
import io
from datetime import datetime, timedelta
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import quote

import httpx
import orjson
from defusedcsv import csv as defusedcsv
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.config import (
    Settings,
    assert_allowed_credential_origin,
    normalize_origin,
)
from portal.core.crypto import TokenCipher, sha256_hex
from portal.core.pagination import parse_page_args, slice_page_items
from portal.core.redis import RedisHelper
from portal.database import CST, release_readonly_session, utcnow_naive
from portal.models import User, UserPlatformCredential
from portal.schemas.common import UpstreamSection
from portal.schemas.newapi import (
    ModelAccountSummaryResponse,
    ModelCatalogItemResponse,
    ModelCatalogQuery,
    ModelCatalogResponse,
    ModelCredentialResponse,
    ModelDashboardOverviewResponse,
    ModelDashboardQuery,
    ModelDashboardResponse,
    ModelDashboardTokensResponse,
    ModelGroupRatioResponse,
    ModelKeyCreateResponse,
    ModelKeyItemResponse,
    ModelKeyListResponse,
    ModelKeyRevealResponse,
    ModelLogItemResponse,
    ModelLogListResponse,
    ModelLogsQuery,
    ModelOverviewFrontendResponse,
    ModelOverviewQuery,
    ModelOverviewResponse,
    ModelPeriodResponse,
    ModelPricingDetailResponse,
    ModelTrendPointResponse,
)
from portal.services.auth.service import write_audit_log
from portal.services.auth.sso_platforms import resolve_runtime_endpoints
from portal.services.integrations.base import (
    ScopedUpstreamCache,
    async_http_request,
    build_meta,
    collect_sections,
    extract_source_items,
    period_window,
    validate_base_url,
)

ADMIN_SESSION_SECONDS = 600
CREDENTIAL_REQUIRED_MSG = "模型平台令牌未配置，请在门户填写 NewAPI 系统访问令牌。"


def _classify_newapi_failure(path: str, message: str | None) -> str:
    msg = str(message or "").casefold()
    if any(w in msg for w in ("token", "令牌", "未登录", "登录已过期")):
        reason = "账户访问令牌未被接受，请核对当前用户的令牌和用户 ID"
    elif any(w in msg for w in ("permission", "forbidden", "权限", "无权")):
        reason = "源平台拒绝访问，请检查当前账户的接口权限"
    elif any(w in msg for w in ("disabled", "未启用", "已禁用")):
        reason = "源平台账户或接口未启用"
    else:
        reason = "源平台拒绝了请求，请在 NewAPI 核对账户授权与接口配置"
    return f"NewAPI：{reason}（{path.split('?')[0]}）。"


def _personal_token_hint(exc: HTTPException) -> str | None:
    if exc.status_code not in (502, 503):
        return None
    detail = str(exc.detail or "")
    if "令牌" in detail or "源授权" in detail:
        return "个人令牌无效或已失效，请在门户点击「配置个人令牌」重新填写。"
    return None


def _raise_mapped_personal_error(exc: HTTPException, *, detail_403: str = "") -> None:
    """统一收敛个人令牌异常，严禁透传上游 401 触发前端门户会话退出。"""
    hint = _personal_token_hint(exc)
    if hint:
        raise HTTPException(400, hint) from exc
    if exc.status_code == 401:
        raise HTTPException(403, "NewAPI：当前账户的访问令牌无效或已过期。") from exc
    if detail_403 and exc.status_code == 403:
        raise HTTPException(403, detail_403) from exc
    raise exc


def mask_token_key(value: Any) -> str:
    raw = str(value or "")
    if not raw or "*" in raw:
        return raw
    if len(raw) <= 8:
        return "****"
    return f"{raw[:4]}**********{raw[-4:]}"


def _extract_session_cookie(resp: httpx.Response) -> str:
    if "session" in resp.cookies:
        return f"session={resp.cookies['session']}"
    for raw_hdr in resp.headers.get_list("set-cookie"):
        parsed = SimpleCookie()
        try:
            parsed.load(raw_hdr)
        except Exception:
            continue
        if "session" in parsed:
            return f"session={parsed['session'].value}"
    return ""


class NewAPIClient:
    """单次请求范围的异步 NewAPI 客户端（多 Worker 会话经 Fernet 加密存 Redis）。"""

    def __init__(
        self,
        *,
        base_url: str,
        settings: Settings,
        redis_helper: RedisHelper,
        user: User,
        credential: UserPlatformCredential | None,
        bypass_cache: bool = False,
    ) -> None:
        self.base = validate_base_url(base_url, system="newapi")
        self.settings = settings
        self.redis = redis_helper
        self.cache = ScopedUpstreamCache(redis_helper, settings)
        self.cipher = TokenCipher(settings.portal_secret_key)
        self.user = user
        self.uid = str(user.id)
        self.credential = credential
        self.bypass_cache = bypass_cache

    def _assert_allowed_target(self) -> str:
        return assert_allowed_credential_origin(
            self.base,
            platform_code="model",
            settings=self.settings,
            label="模型平台地址",
            status_code=503,
        )

    def _credential_matches_origin(self) -> bool:
        if self.credential is None or not self.credential.encrypted_secret:
            return False
        target_origin = normalize_origin(self.base)
        bound = normalize_origin(self.credential.bound_origin)
        return bool(target_origin and bound and target_origin == bound)

    def personal_token(self) -> tuple[str, str]:
        target_origin = self._assert_allowed_target()
        if self.credential is None or not self.credential.encrypted_secret:
            raise HTTPException(503, CREDENTIAL_REQUIRED_MSG)
        bound = normalize_origin(self.credential.bound_origin)
        if not bound or bound != target_origin:
            raise HTTPException(403, "个人令牌绑定的模型平台地址已变更，请重新绑定个人令牌。")
        if (
            self.credential.bound_employee_no
            and self.user.employee_no
            and self.credential.bound_employee_no != self.user.employee_no
        ):
            raise HTTPException(403, "个人令牌绑定的工号与当前门户账号不一致，请重新绑定。")
        try:
            secret = self.cipher.decrypt_text(self.credential.encrypted_secret)
        except ValueError as exc:
            raise HTTPException(503, CREDENTIAL_REQUIRED_MSG) from exc
        ext_id = str(self.credential.external_user_id or "").strip()
        if not ext_id:
            raise HTTPException(503, "NewAPI：请先重新绑定当前账号的个人访问令牌。")
        return secret, ext_id

    def has_personal_token(self) -> bool:
        return self._credential_matches_origin()

    async def request(
        self,
        path: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        raw: bool = False,
        use_cache: bool = True,
        cache_scope: str = "public",
    ) -> tuple[Any, httpx.Response | None]:
        hdrs = {"Accept": "application/json", **(headers or {})}
        url = f"{self.base}{path}"

        async def _execute_raw() -> tuple[Any, httpx.Response]:
            try:
                resp = await async_http_request(
                    method=method,
                    url=url,
                    headers=hdrs,
                    params=params,
                    json_body=json_body,
                    timeout_seconds=8.0,
                )
            except httpx.TimeoutException as exc:
                raise HTTPException(504, "newapi：源平台请求超时。") from exc
            except httpx.HTTPError as exc:
                raise HTTPException(502, "newapi：无法连接源平台或证书验证失败。") from exc

            if resp.status_code >= 400:
                code = (
                    resp.status_code
                    if resp.status_code in (401, 403, 404, 412, 429)
                    else 502
                )
                extra_headers = (
                    {"Retry-After": resp.headers["retry-after"]}
                    if resp.status_code == 429 and resp.headers.get("retry-after")
                    else None
                )
                raise HTTPException(
                    code,
                    f"newapi：源平台返回HTTP {resp.status_code}。",
                    headers=extra_headers,
                )

            if raw:
                return resp.content.decode("utf-8-sig", errors="replace"), resp

            try:
                payload = resp.json()
            except ValueError as exc:
                raise HTTPException(502, "newapi：源平台未返回有效JSON。") from exc

            if not isinstance(payload, dict) or payload.get("success") is not True:
                msg = payload.get("message") if isinstance(payload, dict) else None
                raise HTTPException(502, _classify_newapi_failure(path, msg))
            return payload, resp

        if not (use_cache and method.upper() == "GET" and not raw):
            return await _execute_raw()

        async def _cached_fetch() -> Any:
            payload, _ = await _execute_raw()
            return payload

        payload = await self.cache.get_or_fetch(
            system="newapi",
            scope=cache_scope,
            path=path,
            params=params,
            ttl_seconds=self.settings.upstream_cache_seconds,
            bypass_cache=self.bypass_cache,
            fetcher=_cached_fetch,
        )
        return copy.deepcopy(payload), None

    async def personal_get_or_post(
        self,
        path: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        use_cache: bool = True,
    ) -> Any:
        token, ext_id = self.personal_token()
        payload, _ = await self.request(
            path,
            method=method,
            params=params,
            json_body=json_body,
            headers={"Authorization": f"Bearer {token}", "New-Api-User": ext_id},
            use_cache=use_cache,
            cache_scope=f"u:{self.uid}",
        )
        return payload

    async def verify_personal_token(self, *, use_cache: bool = True) -> dict[str, Any]:
        _, expected_uid = self.personal_token()
        res = await self.personal_get_or_post("/api/user/self", use_cache=use_cache)
        account = res.get("data")
        if not isinstance(account, dict) or str(account.get("id")) != expected_uid:
            raise HTTPException(403, "NewAPI：令牌所属用户与门户身份映射不一致。")
        return account

    async def _admin_auth_headers(self, *, refresh: bool = False) -> dict[str, str]:
        self._assert_allowed_target()
        username = self.settings.newapi_admin_username.strip()
        password = self.settings.newapi_admin_password
        if not (username and password):
            token = self.settings.newapi_admin_token.strip()
            admin_id = self.settings.newapi_admin_user_id.strip()
            if not (token and admin_id):
                raise HTTPException(503, "模型平台服务账号未配置，请联系管理员。")
            return {"Authorization": f"Bearer {token}", "New-Api-User": admin_id}

        sess_key = f"portal:upstream_sess:newapi:{sha256_hex(self.base)[:16]}"
        if not refresh:
            enc = await self.redis.client.get(sess_key)
            if enc:
                try:
                    cached = self.cipher.decrypt_json(str(enc))
                    if isinstance(cached, dict) and cached.get("cookie"):
                        return {
                            "Cookie": str(cached["cookie"]),
                            "New-Api-User": str(cached["user_id"]),
                        }
                except ValueError:
                    pass

        lock_key = f"portal:lock:newapi:{sha256_hex(self.base)[:16]}"
        async with self.redis.distributed_lock(lock_key, ttl_seconds=15):
            if not refresh:
                enc = await self.redis.client.get(sess_key)
                if enc:
                    try:
                        cached = self.cipher.decrypt_json(str(enc))
                        if isinstance(cached, dict) and cached.get("cookie"):
                            return {
                                "Cookie": str(cached["cookie"]),
                                "New-Api-User": str(cached["user_id"]),
                            }
                    except ValueError:
                        pass

            try:
                value, resp = await self.request(
                    "/api/user/login",
                    method="POST",
                    json_body={"username": username, "password": password},
                    use_cache=False,
                )
            except HTTPException as exc:
                raise HTTPException(
                    503, "模型平台管理员登录失败，请核对管理员账号配置。"
                ) from exc

            data = value.get("data") if isinstance(value, dict) else None
            if not isinstance(data, dict) or data.get("id") in (None, ""):
                raise HTTPException(502, "模型平台管理员登录返回结构不正确。")
            if str(data.get("role")) != "100":
                raise HTTPException(503, "模型平台管理员账号权限不足。")
            cookie = _extract_session_cookie(resp) if resp is not None else ""
            if not cookie:
                raise HTTPException(502, "模型平台管理员登录未返回会话。")

            sess_payload = {"cookie": cookie, "user_id": str(data["id"])}
            await self.redis.client.set(
                sess_key,
                self.cipher.encrypt_json(sess_payload),
                ex=ADMIN_SESSION_SECONDS,
            )
            return {"Cookie": cookie, "New-Api-User": str(data["id"])}

    async def admin_get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        hdrs = await self._admin_auth_headers(refresh=False)
        try:
            payload, _ = await self.request(
                path,
                params=params,
                headers=hdrs,
                cache_scope="platform",
            )
            return dict(payload)
        except HTTPException as exc:
            has_creds = bool(
                self.settings.newapi_admin_username.strip()
                and self.settings.newapi_admin_password
            )
            if exc.status_code not in (401, 403) or not has_creds:
                if exc.status_code == 401:
                    raise HTTPException(
                        503, "模型平台管理员令牌无效或已过期，请联系管理员核对配置。"
                    ) from exc
                raise
            hdrs = await self._admin_auth_headers(refresh=True)
            try:
                payload, _ = await self.request(
                    path,
                    params=params,
                    headers=hdrs,
                    use_cache=False,
                )
            except HTTPException as retry_exc:
                if retry_exc.status_code == 401:
                    raise HTTPException(
                        503, "模型平台管理员会话已被拒绝，请联系管理员核对配置。"
                    ) from retry_exc
                raise
            return dict(payload)


async def build_newapi_client(
    session: AsyncSession,
    *,
    user: User,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> NewAPIClient:
    endpoints = await resolve_runtime_endpoints(session, settings)
    base_url = endpoints.get("model") or settings.newapi_base
    cred = await session.scalar(
        select(UserPlatformCredential).where(
            UserPlatformCredential.user_id == user.id,
            UserPlatformCredential.platform_code == "newapi",
        )
    )
    await release_readonly_session(session)
    return NewAPIClient(
        base_url=base_url,
        settings=settings,
        redis_helper=redis_helper,
        user=user,
        credential=cred,
        bypass_cache=bypass_cache,
    )


async def get_credential_status(
    session: AsyncSession,
    *,
    user: User,
    settings: Settings,
    redis_helper: RedisHelper,
) -> ModelCredentialResponse:
    """查询当前用户 NewAPI 个人访问令牌绑定状态。"""
    client = await build_newapi_client(
        session, user=user, settings=settings, redis_helper=redis_helper
    )
    return ModelCredentialResponse(
        configured=client.has_personal_token(),
        user_id=client.credential.external_user_id if client.credential else None,
        platform_base=client.base,
    )


async def save_personal_credential(
    session: AsyncSession,
    *,
    user: User,
    token: str,
    settings: Settings,
    redis_helper: RedisHelper,
    request_id: str,
    client_ip: str,
) -> ModelCredentialResponse:
    """核验并加密绑定当前用户的 NewAPI 个人访问令牌。"""
    cleaned = token.strip()
    if len(cleaned) > 128:
        raise HTTPException(400, "请输入有效的 NewAPI 系统访问令牌。")
    emp = (user.employee_no or "").strip()
    if not emp:
        raise HTTPException(400, "当前账号缺少工号，无法在模型平台定位用户。")

    client = await build_newapi_client(
        session, user=user, settings=settings, redis_helper=redis_helper
    )
    bound_origin = client._assert_allowed_target()
    try:
        search_res = await client.admin_get(
            "/api/user/search",
            {"keyword": emp, "p": 1, "page_size": 10},
        )
    except HTTPException as exc:
        if exc.status_code == 502 and "无法连接" in str(exc.detail):
            raise HTTPException(503, "暂时无法连接模型平台，请稍后重试。") from exc
        raise HTTPException(503, "模型平台用户查询失败，请联系管理员核对管理员凭证。") from exc

    raw_data = search_res.get("data")
    items = extract_source_items(raw_data.get("items") if isinstance(raw_data, dict) else [])
    matched_id: int | None = None
    for row in items:
        if isinstance(row, dict) and str(row.get("username")) == emp:
            if not row.get("id"):
                raise HTTPException(502, "模型平台返回的用户缺少 ID。")
            matched_id = int(row["id"])
            break
    if matched_id is None:
        raise HTTPException(
            400, "模型平台还没有当前工号的账号，请先点击「登录模型服务」完成一次登录。"
        )

    try:
        self_payload, _ = await client.request(
            "/api/user/self",
            headers={"Authorization": f"Bearer {cleaned}", "New-Api-User": str(matched_id)},
            use_cache=False,
        )
    except HTTPException as exc:
        if exc.status_code == 502 and "无法连接" in str(exc.detail):
            raise HTTPException(503, "暂时无法连接模型平台，请稍后重试。") from exc
        raise HTTPException(400, "令牌不正确或已失效，请到模型平台重新生成后重试。") from exc

    account = self_payload.get("data") if isinstance(self_payload, dict) else None
    if not isinstance(account, dict) or str(account.get("id")) != str(matched_id):
        raise HTTPException(400, "令牌与模型平台账号不匹配，请核对后重试。")

    cipher = TokenCipher(settings.portal_secret_key)
    encrypted = cipher.encrypt_text(cleaned)
    now = utcnow_naive()
    cred = await session.scalar(
        select(UserPlatformCredential).where(
            UserPlatformCredential.user_id == user.id,
            UserPlatformCredential.platform_code == "newapi",
        )
    )
    if cred is None:
        session.add(
            UserPlatformCredential(
                user_id=user.id,
                platform_code="newapi",
                external_user_id=str(matched_id),
                bound_employee_no=emp,
                bound_origin=bound_origin,
                encrypted_secret=encrypted,
                created_at=now,
                updated_at=now,
            )
        )
    else:
        cred.external_user_id = str(matched_id)
        cred.bound_employee_no = emp
        cred.bound_origin = bound_origin
        cred.encrypted_secret = encrypted
        cred.updated_at = now

    await write_audit_log(
        session,
        actor_user_id=user.id,
        actor_name=user.name,
        action="model.credential.bind",
        object_type="platform_credential",
        object_id="newapi",
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail={"external_user_id": matched_id},
    )
    await session.commit()
    return ModelCredentialResponse(
        configured=True,
        user_id=matched_id,
        username=str(account.get("username") or ""),
        platform_base=client.base,
    )


async def clear_personal_credential(
    session: AsyncSession,
    *,
    user: User,
    settings: Settings,
    redis_helper: RedisHelper,
    request_id: str,
    client_ip: str,
) -> ModelCredentialResponse:
    """解绑当前用户的 NewAPI 个人访问令牌。"""
    client = await build_newapi_client(
        session, user=user, settings=settings, redis_helper=redis_helper
    )
    await session.execute(
        delete(UserPlatformCredential).where(
            UserPlatformCredential.user_id == user.id,
            UserPlatformCredential.platform_code == "newapi",
        )
    )
    await write_audit_log(
        session,
        actor_user_id=user.id,
        actor_name=user.name,
        action="model.credential.unbind",
        object_type="platform_credential",
        object_id="newapi",
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail={},
    )
    await session.commit()
    return ModelCredentialResponse(configured=False, user_id=None, platform_base=client.base)


async def fetch_model_overview(
    *,
    session: AsyncSession,
    user: User,
    query: ModelOverviewQuery,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> tuple[ModelOverviewResponse, dict[str, Any]]:
    """查询个人或全站模型用量概览。"""
    if query.days not in (7, 30):
        raise HTTPException(400, "日期范围只支持 7 天或 30 天。")

    client = await build_newapi_client(
        session,
        user=user,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass_cache,
    )
    admin_scope = user.role_code == "super_admin"
    emp = (user.employee_no or "").strip()
    if not admin_scope and not emp:
        raise HTTPException(400, "当前账号缺少工号，无法读取模型平台数据。")

    ts_query, dates = period_window(query.days, from_date=query.from_date, to_date=query.to)
    period_model = ModelPeriodResponse(from_date=dates["from"], to=dates["to"])
    model_filter = query.model_id or query.model or "all"
    model_q = {"model_name": model_filter} if model_filter not in ("", "all") else {}

    if admin_scope:
        stat_q = {**ts_query, **model_q}
        daily_q = {**ts_query, "default_time": "day"}
        try:
            account = (await client.admin_get("/api/user/self")).get("data")
        except HTTPException as exc:
            err_sections = {
                name: UpstreamSection(
                    state="failed",
                    data=None,
                    message=str(exc.detail),
                    status=exc.status_code,
                )
                for name in ("statistics", "daily")
            }
            return (
                ModelOverviewResponse(
                    summary=ModelAccountSummaryResponse(),
                    period=period_model,
                    sections=err_sections,
                    account_state="failed",
                    platform_base=client.base,
                    message=str(exc.detail),
                ),
                build_meta("newapi", missing=["account", "statistics", "daily"]),
            )
        if not isinstance(account, dict):
            msg = "模型平台管理员账号返回结构不正确。"
            err_sections = {
                name: UpstreamSection(state="failed", data=None, message=msg)
                for name in ("statistics", "daily")
            }
            return (
                ModelOverviewResponse(
                    summary=ModelAccountSummaryResponse(),
                    period=period_model,
                    sections=err_sections,
                    account_state="failed",
                    platform_base=client.base,
                    message=msg,
                ),
                build_meta("newapi", missing=["account", "statistics", "daily"]),
            )
    else:
        stat_q = {**ts_query, "username": emp, **model_q}
        daily_q = {**ts_query, "username": emp}
        try:
            val = await client.admin_get(
                "/api/user/search",
                {"keyword": emp, "p": 1, "page_size": 10},
            )
        except HTTPException as exc:
            err_sections = {
                name: UpstreamSection(
                    state="failed",
                    data=None,
                    message=str(exc.detail),
                    status=exc.status_code,
                )
                for name in ("statistics", "daily")
            }
            return (
                ModelOverviewResponse(
                    summary=ModelAccountSummaryResponse(),
                    period=period_model,
                    sections=err_sections,
                    account_state="failed",
                    platform_base=client.base,
                    message=str(exc.detail),
                ),
                build_meta("newapi", missing=["account", "statistics", "daily"]),
            )
        found_items = extract_source_items(
            (val.get("data") or {}).get("items") if val.get("data") else []
        )
        account = next(
            (u for u in found_items if isinstance(u, dict) and str(u.get("username")) == emp),
            None,
        )
        if account is None:
            msg = "模型平台还没有当前工号的账号，请先从门户点击「登录模型服务」完成一次登录。"
            nc_sections = {
                name: UpstreamSection(state="not_connected", data=None, message=msg)
                for name in ("statistics", "daily")
            }
            return (
                ModelOverviewResponse(
                    summary=ModelAccountSummaryResponse(),
                    period=period_model,
                    sections=nc_sections,
                    account_state="not_found",
                    platform_base=client.base,
                    message=msg,
                ),
                build_meta("newapi", missing=["account", "statistics", "daily"]),
            )

    sections = await collect_sections(
        {
            "statistics": client.admin_get("/api/log/stat", stat_q),
            "daily": client.admin_get("/api/data/", daily_q),
        }
    )
    if model_filter not in ("", "all") and sections["daily"].state == "ready":
        daily_rows = extract_source_items((sections["daily"].data or {}).get("data"))
        if all(isinstance(r, dict) and "model_name" in r for r in daily_rows):
            daily_copy = sections["daily"].model_copy(deep=True)
            daily_copy.data["data"] = [r for r in daily_rows if r["model_name"] == model_filter]
            sections["daily"] = daily_copy
        else:
            sections["daily"] = UpstreamSection(
                state="not_connected",
                data=None,
                message="源日汇总未提供已确认的模型维度，不能按模型拆分。",
            )

    req_count = account.get("request_count")
    if admin_scope:
        try:
            logs_res = await client.admin_get(
                "/api/log/", {"type": 2, "p": 1, "page_size": 1}
            )
            req_count = (logs_res.get("data") or {}).get("total")
        except HTTPException:
            req_count = None

    summary = ModelAccountSummaryResponse(
        id=account.get("id"),
        username=account.get("username"),
        group=account.get("group"),
        quota=account.get("quota"),
        used_quota=account.get("used_quota"),
        request_count=req_count,
        quota_unit="源平台原始额度单位",
    )
    model_out = ModelOverviewResponse(
        summary=summary,
        period=period_model,
        sections=sections,
        account_state="ready",
        platform_base=client.base,
        frontend=ModelOverviewFrontendResponse(
            model_live={
                "summary": summary.model_dump(),
                "period": dates,
                "sections": {k: v.model_dump() for k, v in sections.items()},
            }
        ),
    )
    return model_out, build_meta(
        "newapi",
        missing=[k for k, v in sections.items() if v.state != "ready"],
    )


async def fetch_model_dashboard(
    *,
    session: AsyncSession,
    user: User,
    query: ModelDashboardQuery,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> tuple[ModelDashboardResponse, dict[str, Any]]:
    """查询模型服务驾驶舱（站点状态、服务质量与管理员全站汇总）。"""
    if query.days not in (7, 30):
        raise HTTPException(400, "日期范围只支持 7 天或 30 天。")

    client = await build_newapi_client(
        session,
        user=user,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass_cache,
    )

    async def _pub_get(path: str, p: dict[str, Any] | None = None) -> Any:
        payload, _ = await client.request(path, params=p, cache_scope="public")
        return payload

    if query.site.lower() in ("1", "true"):
        site_sections = await collect_sections({"site": _pub_get("/api/status")})
        return (
            ModelDashboardResponse(sections=site_sections, history=None, token_history=None),
            build_meta(
                "newapi",
                scope="authorized",
                missing=[k for k, v in site_sections.items() if v.state != "ready"],
            ),
        )

    sections = await collect_sections(
        {
            "quality": _pub_get("/api/perf-metrics/summary", {"hours": 24}),
            "rankings": _pub_get("/api/rankings"),
            "site": _pub_get("/api/status"),
            "notice": _pub_get("/api/notice"),
            "uptime": _pub_get("/api/uptime/status"),
        }
    )

    if query.overview == "platform":
        def _sec_data(name: str) -> dict[str, Any]:
            sec = sections.get(name)
            return (
                (sec.data.get("data") or {})
                if sec is not None and sec.state == "ready" and isinstance(sec.data, dict)
                else {}
            )

        quality = _sec_data("quality")
        rankings = _sec_data("rankings")
        now_ts = int(datetime.now(CST).timestamp())
        end = int(quality.get("window_end") or now_ts)
        window = {
            "start_timestamp": int(quality.get("window_start") or (end - 24 * 3600)),
            "end_timestamp": end,
        }

        models_map: dict[str, dict[str, Any]] = {}
        for row in [*(rankings.get("models") or []), *(quality.get("models") or [])]:
            if not isinstance(row, dict):
                continue
            mname = str(row.get("model_name") or row.get("name") or "")
            if mname:
                models_map.setdefault(mname, {}).update(row, model_name=mname)

        today_zero = datetime.now(CST).replace(hour=0, minute=0, second=0, microsecond=0)
        trend_window = {
            "start_timestamp": int((today_zero - timedelta(days=query.days - 1)).timestamp()),
            "end_timestamp": now_ts,
        }
        admin_queries: dict[str, Any] = {
            "window_calls": client.admin_get(
                "/api/log/", {**window, "type": 2, "p": 1, "page_size": 1}
            ),
            "daily": client.admin_get("/api/data/", {**trend_window, "default_time": "day"}),
            "stat": client.admin_get("/api/log/stat", window),
        }
        for mname in models_map:
            base_q = {"type": 2, "p": 1, "page_size": 1, "model_name": mname}
            admin_queries[f"total:{mname}"] = client.admin_get("/api/log/", base_q)
            admin_queries[f"window:{mname}"] = client.admin_get("/api/log/", {**base_q, **window})
        sections.update(await collect_sections(admin_queries))

        for mname, mrow in models_map.items():
            mrow["total_requests"] = _sec_data(f"total:{mname}").get("total")
            mrow["count"] = _sec_data(f"window:{mname}").get("total")

        summary: dict[str, Any] = dict(quality.get("summary") or {})
        if not any(
            isinstance(summary.get(k), (int, float))
            for k in ("success_rate", "avg_latency_ms", "avg_tps")
        ):
            weighted = [
                r for r in models_map.values() if isinstance(r.get("count"), int) and r["count"] > 0
            ]
            for metric_key, digits in (("success_rate", 2), ("avg_latency_ms", 0), ("avg_tps", 1)):
                pairs = [
                    (float(r[metric_key]), int(r["count"]))
                    for r in weighted
                    if isinstance(r.get(metric_key), (int, float))
                ]
                if not pairs:
                    continue
                total_w = sum(w for _, w in pairs)
                summary[metric_key] = round(
                    sum(v * w for v, w in pairs) / total_w
                    if total_w
                    else sum(v for v, _ in pairs) / len(pairs),
                    digits,
                )
        summary["request_count"] = _sec_data("window_calls").get("total")
        summary.setdefault("window_start", window["start_timestamp"])
        summary.setdefault("window_end", window["end_timestamp"])

        daily_raw = sections["daily"].data if "daily" in sections else None
        daily_inner = daily_raw.get("data") if isinstance(daily_raw, dict) else []
        daily_list = daily_inner if isinstance(daily_inner, list) else []
        per_day: dict[str, dict[str, Any]] = {}
        tokens_by_model: dict[str, int] = {}
        for row in daily_list:
            if not isinstance(row, dict):
                continue
            ts = row.get("created_at")
            if not isinstance(ts, (int, float)):
                continue
            day_key = datetime.fromtimestamp(ts, CST).strftime("%Y-%m-%d")
            bucket = per_day.setdefault(
                day_key, {"date": day_key, "calls": 0, "tokens": 0, "quota": 0}
            )
            bucket["calls"] += int(row.get("count") or 0)
            bucket["tokens"] += int(row.get("token_used") or 0)
            bucket["quota"] += int(row.get("quota") or 0)
            mname = str(row.get("model_name") or "")
            tokens_by_model[mname] = tokens_by_model.get(mname, 0) + int(
                row.get("token_used") or 0
            )
        trend = [ModelTrendPointResponse(**per_day[k]) for k in sorted(per_day)]
        for mname, mrow in models_map.items():
            mrow["tokens"] = tokens_by_model.get(mname)
        for row in quality.get("models") or []:
            if isinstance(row, dict):
                merged = models_map.get(str(row.get("model_name") or "")) or {}
                if merged.get("count") is not None:
                    row["calls"] = merged["count"]

        stat = _sec_data("stat")
        live: dict[str, int | float] = {
            k: stat[k]
            for k in ("rpm", "tpm", "quota")
            if isinstance(stat.get(k), (int, float))
        }
        missing = [
            k
            for k in (
                "quality",
                "rankings",
                "site",
                "notice",
                "uptime",
                "window_calls",
                "daily",
                "stat",
            )
            if k not in sections or sections[k].state != "ready"
        ]
        model_out = ModelDashboardResponse(
            sections=sections,
            overview=ModelDashboardOverviewResponse(
                summary=summary,
                models=list(models_map.values()),
                trend=trend,
                days=query.days,
                tokens=ModelDashboardTokensResponse(
                    total=sum(pt.tokens for pt in trend),
                    by_model=tokens_by_model,
                ),
                live=live,
            ),
        )
        return model_out, build_meta("newapi", scope="authorized", missing=missing)

    if query.calls.lower() in ("1", "true"):
        q_sec = sections.get("quality")
        q_data = q_sec.data if q_sec is not None and q_sec.state == "ready" else None
        inner = q_data.get("data") if isinstance(q_data, dict) else None
        if isinstance(inner, dict):
            rows = [
                r
                for r in (inner.get("models") or [])
                if isinstance(r, dict) and r.get("model_name")
            ]
            if rows:
                end = int(inner.get("window_end") or datetime.now(CST).timestamp())
                win = {
                    "start_timestamp": int(inner.get("window_start") or (end - 24 * 3600)),
                    "end_timestamp": end,
                }
                call_map = await collect_sections(
                    {
                        str(r["model_name"]): client.admin_get(
                            "/api/log/",
                            {
                                **win,
                                "type": 2,
                                "p": 1,
                                "page_size": 1,
                                "model_name": r["model_name"],
                            },
                        )
                        for r in rows
                    }
                )
                for r in rows:
                    res = call_map.get(str(r["model_name"]))
                    if res is not None and res.state == "ready":
                        d = (res.data or {}).get("data")
                        if isinstance(d, dict) and isinstance(d.get("total"), int):
                            r["calls"] = d["total"]

    missing = ["global_daily_history"] + [
        k for k, v in sections.items() if v.state != "ready"
    ]
    model_pub = ModelDashboardResponse(
        sections=sections,
        history=None,
        token_history=None,
        message="公开质量按源返回窗口；未接管理员全站7/30天历史。",
        frontend={"model_public": {k: v.model_dump() for k, v in sections.items()}},
    )
    return model_pub, build_meta("newapi", scope="authorized", missing=missing)


async def fetch_model_catalog(
    *,
    session: AsyncSession,
    user: User,
    query: ModelCatalogQuery,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> tuple[ModelCatalogResponse, dict[str, Any]]:
    """分页筛选模型价格目录及个人可用模型。"""
    scope = query.catalog_scope or "pricing"
    if scope not in ("pricing", "available"):
        raise HTTPException(400, "模型目录范围不正确。")

    client = await build_newapi_client(
        session,
        user=user,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass_cache,
    )

    available: list[str] | None = None
    token_notice = ""
    if client.has_personal_token():
        try:
            await client.verify_personal_token(use_cache=not bypass_cache)
            avail_res = await client.personal_get_or_post("/api/user/models")
            avail_data = avail_res.get("data")
            if not isinstance(avail_data, list):
                raise HTTPException(502, "NewAPI可用模型列表结构不正确。")
            available = [str(m) for m in avail_data]
        except HTTPException as exc:
            hint = _personal_token_hint(exc)
            if hint or exc.status_code in (401, 403):
                available = None
                token_notice = hint or "个人令牌不可用，当前仅展示公开价格目录。"
            else:
                raise

    resp_payload, _ = await client.request("/api/pricing", cache_scope="public")
    vendors = {
        v["id"]: v.get("name", "")
        for v in resp_payload.get("vendors", [])
        if isinstance(v, dict) and "id" in v
    }
    raw_groups = resp_payload.get("group_ratio")
    groups = (
        [ModelGroupRatioResponse(name=str(k), ratio=v) for k, v in raw_groups.items()]
        if isinstance(raw_groups, dict)
        else []
    )

    q_norm = query.q.casefold()
    items: list[ModelCatalogItemResponse] = []
    for row in extract_source_items(resp_payload.get("data")):
        if not isinstance(row, dict):
            continue
        name = row.get("model_name")
        if not isinstance(name, str) or not name:
            raise HTTPException(502, "NewAPI价格目录缺少model_name。")
        is_avail = (name in available) if available is not None else None
        if scope == "available" and available is not None and name not in available:
            continue
        desc = str(row.get("description") or "")
        if q_norm and q_norm not in (name + desc).casefold():
            continue

        tags_raw = row.get("tags", "")
        tag_list = (
            [t.strip() for t in tags_raw.split(",") if t.strip()]
            if isinstance(tags_raw, str)
            else []
        )
        try:
            ratio = float(row.get("model_ratio") or 0)
        except (TypeError, ValueError):
            ratio = 0.0
        try:
            completion = float(row.get("completion_ratio") or 0)
        except (TypeError, ValueError):
            completion = 0.0
        if row.get("quota_type") == 1:
            price_mode, input_usd, output_usd = "per_call", None, None
        else:
            price_mode = "per_token"
            input_usd = round(ratio * 2, 4)
            output_usd = round(ratio * 2 * completion, 4)

        items.append(
            ModelCatalogItemResponse(
                id=name,
                name=name,
                description=desc,
                vendor=vendors.get(row.get("vendor_id"), row.get("owner_by", "")),
                tags=tag_list,
                groups=row.get("enable_groups", []),
                state="源目录可见",
                available=is_avail,
                price_mode=price_mode,
                per_call_usd=row.get("model_price"),
                input_usd_per_million=input_usd,
                output_usd_per_million=output_usd,
                input_fen_per_million=None,
                output_fen_per_million=None,
                ttft_ms=None,
                pricing=ModelPricingDetailResponse(
                    quota_type=row.get("quota_type"),
                    model_ratio=row.get("model_ratio"),
                    completion_ratio=row.get("completion_ratio"),
                    model_price=row.get("model_price"),
                    billing_mode=row.get("billing_mode"),
                ),
            )
        )

    paged, p, s, total = slice_page_items(items, page=query.page, page_size=query.page_size)
    model_out = ModelCatalogResponse(
        items=paged,
        page=p,
        page_size=s,
        total=total,
        groups=groups,
        message=token_notice or None,
    )
    return model_out, build_meta("newapi", scope="self" if available is not None else "authorized")


def _build_log_params(query: ModelLogsQuery) -> dict[str, Any]:
    ts_query, _ = period_window(30, from_date=query.from_date, to_date=query.to)
    out: dict[str, Any] = dict(ts_query)
    model = query.model_id or query.model or "all"
    if model not in ("", "all"):
        out["model_name"] = model
    status = query.status or "all"
    if status not in ("", "all", "成功", "失败"):
        raise HTTPException(400, "调用结果筛选不正确。")
    if status not in ("", "all"):
        out["type"] = 2 if status == "成功" else 5
    return out


def _serialize_log_row(row: dict[str, Any], uid: str) -> ModelLogItemResponse:
    ts = row.get("created_at")
    raw_type = row.get("type")
    type_key = int(raw_type) if isinstance(raw_type, int) else -1
    return ModelLogItemResponse(
        id=str(row.get("id", "")),
        owner=uid,
        model=str(row.get("model_name", "")),
        time=(
            datetime.fromtimestamp(ts, CST).strftime("%Y-%m-%d %H:%M:%S")
            if isinstance(ts, (int, float))
            else ""
        ),
        status={2: "成功", 5: "失败"}.get(type_key, "其他"),
        type=row.get("type"),
        use_time_ms=(
            row["use_time"] * 1000 if isinstance(row.get("use_time"), (int, float)) else None
        ),
        input_tokens=row.get("prompt_tokens"),
        output_tokens=row.get("completion_tokens"),
        token_name=str(row.get("token_name", "")),
        code=None,
        http_status=None,
    )


async def fetch_model_logs(
    *,
    session: AsyncSession,
    user: User,
    query: ModelLogsQuery,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> tuple[ModelLogListResponse, dict[str, Any]]:
    """分页查询模型调用日志。"""
    client = await build_newapi_client(
        session,
        user=user,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass_cache,
    )
    admin_scope = user.role_code == "super_admin"
    emp = (user.employee_no or "").strip()
    if not admin_scope and not emp:
        raise HTTPException(400, "当前账号缺少工号，无法读取模型平台日志。")

    page, size = parse_page_args(query.page, query.page_size)
    upstream_q: dict[str, Any] = {**_build_log_params(query), "p": page, "page_size": size}
    if not admin_scope:
        upstream_q["username"] = emp
    res = await client.admin_get("/api/log/", upstream_q)
    val = res.get("data")
    items = [
        _serialize_log_row(r, client.uid)
        for r in extract_source_items(val)
        if isinstance(r, dict)
    ]
    model_out = ModelLogListResponse(
        items=items,
        page=page,
        page_size=size,
        total=val.get("total") if isinstance(val, dict) else None,
    )
    return model_out, build_meta("newapi")


def build_logs_csv(items: list[ModelLogItemResponse]) -> bytes:
    """导出 UTF-8 BOM CSV，由 defusedcsv 处理公式注入转义。"""
    output = io.StringIO(newline="")
    writer = defusedcsv.writer(output)
    writer.writerow(("时间", "模型", "结果", "耗时毫秒", "输入Token", "输出Token", "来源密钥"))
    for row in items:
        writer.writerow(
            [
                row.time,
                row.model,
                row.status,
                row.use_time_ms,
                row.input_tokens,
                row.output_tokens,
                row.token_name,
            ]
        )
    return ("\ufeff" + output.getvalue()).encode("utf-8")


async def export_model_logs_csv(
    *,
    session: AsyncSession,
    user: User,
    query: ModelLogsQuery,
    settings: Settings,
    redis_helper: RedisHelper,
) -> bytes:
    """导出个人模型调用日志 CSV。"""
    client = await build_newapi_client(
        session,
        user=user,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=True,
    )
    try:
        await client.verify_personal_token(use_cache=False)
        token, ext_id = client.personal_token()
        raw_text, _ = await client.request(
            "/api/log/self/export",
            params=_build_log_params(query),
            headers={"Authorization": f"Bearer {token}", "New-Api-User": ext_id},
            raw=True,
            use_cache=False,
        )
    except HTTPException as exc:
        _raise_mapped_personal_error(exc)

    try:
        lines = [
            orjson.loads(line)
            for line in str(raw_text).splitlines()
            if line.strip()
        ]
    except orjson.JSONDecodeError as exc:
        raise HTTPException(502, "NewAPI日志导出格式不正确。") from exc

    if not lines or not isinstance(lines[-1], dict) or lines[-1].get("success") is not True:
        raise HTTPException(502, "NewAPI日志导出未完整成功，未生成CSV。")
    records = [r for r in lines[:-1] if isinstance(r, dict)]
    if (lines[-1].get("data") or {}).get("count") != len(records):
        raise HTTPException(502, "源导出记录数量不完整。")
    return build_logs_csv([_serialize_log_row(r, client.uid) for r in records])


async def list_model_keys(
    *,
    session: AsyncSession,
    user: User,
    page: int,
    page_size: int,
    settings: Settings,
    redis_helper: RedisHelper,
) -> tuple[ModelKeyListResponse, dict[str, Any]]:
    """分页列出当前用户个人 API 密钥。"""
    client = await build_newapi_client(
        session, user=user, settings=settings, redis_helper=redis_helper, bypass_cache=True
    )
    p, size = parse_page_args(page, page_size)
    try:
        await client.verify_personal_token(use_cache=False)
        res = await client.personal_get_or_post(
            "/api/token/",
            params={"p": p, "page_size": size},
            use_cache=False,
        )
    except HTTPException as exc:
        hint = _personal_token_hint(exc)
        if hint or exc.status_code in (401, 403):
            return (
                ModelKeyListResponse(
                    items=[],
                    total=0,
                    state="not_connected",
                    message=hint or "个人令牌不可用或已失效，请在门户重新填写。",
                ),
                build_meta("newapi"),
            )
        raise

    val = res.get("data")
    items = [
        ModelKeyItemResponse(
            id=str(r["id"]),
            owner=client.uid,
            name=str(r.get("name", "")),
            status=r.get("status"),
            remain_quota=r.get("remain_quota"),
            used_quota=r.get("used_quota"),
            unlimited_quota=r.get("unlimited_quota"),
            expired_time=r.get("expired_time"),
            created_time=r.get("created_time"),
            accessed_time=r.get("accessed_time"),
            masked=mask_token_key(r.get("key")),
        )
        for r in extract_source_items(val)
        if isinstance(r, dict)
    ]
    return (
        ModelKeyListResponse(
            items=items,
            page=p,
            page_size=size,
            total=val.get("total") if isinstance(val, dict) else None,
        ),
        build_meta("newapi"),
    )


async def create_model_key(
    *,
    session: AsyncSession,
    user: User,
    name: str,
    settings: Settings,
    redis_helper: RedisHelper,
) -> tuple[ModelKeyCreateResponse, dict[str, Any]]:
    """在 NewAPI 新建个人 API 密钥。"""
    cleaned_name = name.strip()
    if len(cleaned_name.encode("utf-8")) > 50:
        raise HTTPException(400, "密钥名称不能超过 50 字节。")

    client = await build_newapi_client(
        session, user=user, settings=settings, redis_helper=redis_helper, bypass_cache=True
    )
    try:
        await client.verify_personal_token(use_cache=False)
        await client.personal_get_or_post(
            "/api/token/",
            method="POST",
            json_body={"name": cleaned_name, "expired_time": -1, "unlimited_quota": True},
            use_cache=False,
        )
    except HTTPException as exc:
        if exc.status_code == 504:
            raise HTTPException(504, "NewAPI 请求超时。请先刷新密钥列表确认结果。") from exc
        _raise_mapped_personal_error(exc)
    return ModelKeyCreateResponse(name=cleaned_name), build_meta("newapi")


async def reveal_model_key(
    *,
    session: AsyncSession,
    user: User,
    key_id: str,
    settings: Settings,
    redis_helper: RedisHelper,
) -> tuple[ModelKeyRevealResponse, dict[str, Any]]:
    """揭示指定 API 密钥明文。"""
    if not key_id.isdecimal():
        raise HTTPException(400, "密钥ID必须是数字。")
    client = await build_newapi_client(
        session, user=user, settings=settings, redis_helper=redis_helper, bypass_cache=True
    )
    try:
        await client.verify_personal_token(use_cache=False)
        resp = await client.personal_get_or_post(
            f"/api/token/{quote(key_id, safe='')}/key",
            method="POST",
            use_cache=False,
        )
    except HTTPException as exc:
        _raise_mapped_personal_error(
            exc,
            detail_403=(
                f"{exc.detail} 请核对账户绑定及访问令牌的 profile:read 和 api_key:reveal 权限。"
            ),
        )

    data = resp.get("data")
    key_val = data.get("key") if isinstance(data, dict) else None
    if not isinstance(key_val, str) or not key_val.strip():
        raise HTTPException(502, "NewAPI未返回密钥。")
    return ModelKeyRevealResponse(key=key_val), build_meta("newapi")
