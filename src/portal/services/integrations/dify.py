"""智能体广场（Dify）异步服务适配：Redis 加密多 Worker 会话共享、单次 401 重试与实时个人收藏。"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
import orjson
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.config import (
    Settings,
    assert_allowed_credential_origin,
    normalize_origin,
)
from portal.core.crypto import TokenCipher, sha256_hex
from portal.core.pagination import slice_page_items
from portal.core.redis import RedisHelper
from portal.database import CST, release_readonly_session
from portal.models import ExternalAppRef, User, UserPlatformCredential
from portal.schemas.dify import (
    AgentAppResponse,
    AgentConversationItemResponse,
    AgentDatasetItemResponse,
    AgentFavoriteItemResponse,
    AgentFavoritesResponse,
    AgentListQuery,
    AgentListResponse,
    AgentSectionResponse,
    AgentSnapshotResponse,
    AgentSubsectionResponse,
    AgentTemplateItemResponse,
    AgentTemplatesResponse,
    AgentWorkflowRunItemResponse,
)
from portal.services.auth.service import write_audit_log
from portal.services.auth.sso_platforms import resolve_runtime_endpoints
from portal.services.integrations.base import (
    ScopedUpstreamCache,
    async_http_request,
    build_meta,
    collect_sections,
    extract_source_items,
    make_missing_section,
    validate_base_url,
)

SESSION_CACHE_SECONDS = 1500
DIFY_MODES: dict[str, str] = {
    "chat": "对话应用",
    "agent-chat": "智能体",
    "advanced-chat": "Chatflow",
    "workflow": "工作流",
    "completion": "文本生成",
}
_URL_PREFIX_MAP: dict[str, str] = {
    "chat": "chat",
    "agent-chat": "chat",
    "advanced-chat": "chat",
    "completion": "completion",
    "workflow": "workflow",
}


class DifyAccountMissingError(HTTPException):
    """门户用户尚未通过 OIDC 在 Dify 初始化账号（会话接口返回 404）。"""

    def __init__(self, detail: str) -> None:
        super().__init__(status_code=503, detail=detail)


def _dify_time(value: Any) -> str:
    try:
        return datetime.fromtimestamp(int(value), CST).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return ""


def _parse_set_cookies(resp: httpx.Response) -> dict[str, str]:
    jar: dict[str, str] = {str(k): str(v) for k, v in resp.cookies.items()}
    for raw_hdr in resp.headers.get_list("set-cookie"):
        parsed = SimpleCookie()
        try:
            parsed.load(raw_hdr)
        except Exception:
            continue
        for k, morsel in parsed.items():
            jar[str(k)] = str(morsel.value)
    return jar


def _pick_csrf(cookies: dict[str, str]) -> str:
    return cookies.get("__Host-csrf_token") or cookies.get("csrf_token") or ""


def _json_or_502(resp: httpx.Response, label: str) -> Any:
    try:
        return orjson.loads(resp.content)
    except ValueError as exc:
        raise HTTPException(502, f"{label}返回了非 JSON 响应。") from exc


def _dataset_url(base: str, dataset_id: Any) -> str:
    cleaned = base.rstrip("/")
    if cleaned and dataset_id:
        return f"{cleaned}/datasets/{quote(str(dataset_id), safe='')}/documents"
    return ""


async def _load_personal_console_cred(
    session: AsyncSession,
    *,
    user_id: int,
    cipher: TokenCipher,
    expected_origin: str,
) -> dict[str, str] | None:
    row = await session.scalar(
        select(UserPlatformCredential).where(
            UserPlatformCredential.user_id == user_id,
            UserPlatformCredential.platform_code == "dify",
        )
    )
    await release_readonly_session(session)
    if row is None:
        return None
    bound = normalize_origin(row.bound_origin)
    if not expected_origin or not bound or bound != expected_origin:
        return None
    try:
        payload = cipher.decrypt_json(row.encrypted_secret)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    email = str(payload.get("email") or "").strip()
    password = str(payload.get("password") or "")
    if email and password:
        return {"email": email, "password": password}
    return None


class DifyConsoleSessionClient:
    """支持工作区服务账号与个人账号隔离的异步 Dify 控制台客户端（Cookie 加密存 Redis）。"""

    def __init__(
        self,
        *,
        base_url: str,
        settings: Settings,
        redis_helper: RedisHelper,
        bypass_cache: bool = False,
    ) -> None:
        self.base = validate_base_url(base_url, system="dify")
        self.settings = settings
        self.redis = redis_helper
        self.cache = ScopedUpstreamCache(redis_helper, settings)
        self.cipher = TokenCipher(settings.portal_secret_key)
        self.bypass_cache = bypass_cache

    def has_service_config(self) -> bool:
        s = self.settings
        if s.dify_session_endpoint.strip() and s.dify_session_secret.strip():
            return True
        if (s.dify_service_bridge.strip() or s.dify_sso_bridge.strip()) and (
            s.dify_service_secret or s.dify_sso_secret
        ):
            return True
        return bool(s.dify_console_email.strip() and s.dify_console_password)

    def has_personal_bridge_config(self) -> bool:
        s = self.settings
        if s.dify_session_endpoint.strip() and s.dify_session_secret.strip():
            return True
        return bool(s.dify_sso_bridge.strip() and s.dify_sso_secret)

    async def _login_via_session_endpoint(
        self,
        *,
        endpoint: str,
        secret: str,
        employee: str = "",
        service: bool = False,
    ) -> dict[str, Any]:
        params = {"service": "1"} if service else {"employee_no": employee}
        url = str(httpx.URL(endpoint.strip().rstrip("/")).copy_merge_params(params))
        try:
            resp = await async_http_request(
                method="GET",
                url=url,
                headers={"X-Dify-Secret": secret, "Accept": "application/json"},
                timeout_seconds=15.0,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(502, "无法连接 Dify 会话服务。") from exc
        if resp.status_code == 404 and not service:
            raise DifyAccountMissingError(
                "Dify：当前账号还未在智能体平台登录过，请先在门户点击「登录智能体平台」完成一次登录。"
            )
        if resp.status_code >= 400:
            raise HTTPException(502, f"Dify：会话签发失败（HTTP {resp.status_code}）。")
        value = _json_or_502(resp, "Dify 会话服务")
        data = value.get("data") if isinstance(value, dict) else None
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("access_token"), str)
            or not isinstance(data.get("csrf_token"), str)
        ):
            raise HTTPException(502, "Dify：会话服务返回异常。")
        cookies = {
            "__Host-access_token": data["access_token"],
            "__Host-csrf_token": data["csrf_token"],
        }
        return {"cookies": cookies, "csrf": data["csrf_token"]}

    def _assert_allowed_base(self) -> str:
        return assert_allowed_credential_origin(
            self.base,
            platform_code="agent",
            settings=self.settings,
            label="智能体平台地址",
            status_code=503,
        )

    async def _login_via_bridge(
        self,
        *,
        bridge: str,
        secret: str,
        payload: dict[str, Any],
        label: str,
    ) -> dict[str, Any]:
        self._assert_allowed_base()
        bridge_clean = bridge.strip().rstrip("/")
        try:
            ticket_resp = await async_http_request(
                method="POST",
                url=f"{bridge_clean}/ticket",
                headers={
                    "Content-Type": "application/json; charset=utf-8",
                    "X-Bridge-Secret": secret,
                },
                json_body=payload,
                timeout_seconds=45.0,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"无法连接 Dify {label}接口。") from exc
        if ticket_resp.status_code >= 400:
            raise HTTPException(502, f"Dify {label}接口返回 HTTP {ticket_resp.status_code}。")
        body = _json_or_502(ticket_resp, f"Dify {label}接口")
        launch_url = str((body.get("data") or {}).get("url") or "").strip()
        target_origin = normalize_origin(launch_url)
        base_origin = normalize_origin(self.base)
        if not launch_url or not target_origin or target_origin != base_origin:
            raise HTTPException(502, f"Dify：{label}地址与平台不一致。")
        try:
            consume_resp = await async_http_request(
                method="GET",
                url=launch_url,
                timeout_seconds=20.0,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"Dify：无法建立{label}会话。") from exc
        if consume_resp.status_code != 302:
            raise HTTPException(502, f"Dify：{label}未返回有效跳转。")
        cookies = _parse_set_cookies(consume_resp)
        csrf = _pick_csrf(cookies)
        if not csrf:
            raise HTTPException(502, f"Dify：{label}未返回 CSRF 令牌。")
        return {"cookies": cookies, "csrf": csrf}

    async def _login_via_password(self, email: str, password: str) -> dict[str, Any]:
        self._assert_allowed_base()
        payload = {
            "email": email.strip(),
            "password": base64.b64encode(password.encode("utf-8")).decode("ascii"),
            "remember_me": True,
            "language": "zh-Hans",
        }
        try:
            resp = await async_http_request(
                method="POST",
                url=f"{self.base}/console/api/login",
                headers={"Content-Type": "application/json; charset=utf-8"},
                json_body=payload,
                timeout_seconds=8.0,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(502, "无法连接 Dify 控制台登录接口。") from exc
        if resp.status_code >= 400:
            raise HTTPException(502, f"Dify 控制台登录返回 HTTP {resp.status_code}。")
        value = _json_or_502(resp, "Dify 控制台登录")
        if not isinstance(value, dict) or value.get("result") != "success":
            raise HTTPException(502, "Dify 控制台登录未成功。")
        cookies = _parse_set_cookies(resp)
        csrf = _pick_csrf(cookies)
        if not csrf:
            raise HTTPException(502, "Dify 控制台未返回 CSRF 令牌。")
        return {"cookies": cookies, "csrf": csrf}

    async def _get_or_login(
        self,
        *,
        sess_key: str,
        lock_key: str,
        refresh: bool,
        login_fn: Any,
    ) -> dict[str, Any]:
        if not refresh:
            raw = await self.redis.client.get(sess_key)
            if raw:
                try:
                    cached = self.cipher.decrypt_json(str(raw))
                    if isinstance(cached, dict) and cached.get("csrf") and cached.get("cookies"):
                        return dict(cached)
                except ValueError:
                    pass

        async with self.redis.distributed_lock(lock_key, ttl_seconds=20):
            if not refresh:
                raw = await self.redis.client.get(sess_key)
                if raw:
                    try:
                        cached = self.cipher.decrypt_json(str(raw))
                        if (
                            isinstance(cached, dict)
                            and cached.get("csrf")
                            and cached.get("cookies")
                        ):
                            return dict(cached)
                    except ValueError:
                        pass
            fresh: dict[str, Any] = dict(await login_fn())
            await self.redis.client.set(
                sess_key,
                self.cipher.encrypt_json(fresh),
                ex=SESSION_CACHE_SECONDS,
            )
            return fresh

    async def service_session(self, *, refresh: bool = False) -> dict[str, Any]:
        s = self.settings
        if not self.has_service_config():
            raise HTTPException(503, "Dify：请先在环境变量配置工作区服务账号或会话桥。")

        base_hash = sha256_hex(self.base)[:16]
        sess_key = f"portal:upstream_sess:dify:svc:{base_hash}"
        lock_key = f"portal:lock:dify:svc:{base_hash}"

        async def _login() -> dict[str, Any]:
            if s.dify_session_endpoint.strip() and s.dify_session_secret.strip():
                return await self._login_via_session_endpoint(
                    endpoint=s.dify_session_endpoint,
                    secret=s.dify_session_secret,
                    service=True,
                )
            bridge = s.dify_service_bridge.strip() or s.dify_sso_bridge.strip()
            secret = s.dify_service_secret or s.dify_sso_secret
            if bridge and secret:
                return await self._login_via_bridge(
                    bridge=bridge,
                    secret=secret,
                    payload={"service": True},
                    label="服务会话",
                )
            return await self._login_via_password(s.dify_console_email, s.dify_console_password)

        return await self._get_or_login(
            sess_key=sess_key,
            lock_key=lock_key,
            refresh=refresh,
            login_fn=_login,
        )

    async def personal_session(
        self,
        *,
        db: AsyncSession,
        user: User,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """解析当前门户用户的 Dify 个人会话（严禁回退工作区共享服务账号）。"""
        s = self.settings
        target_origin = self._assert_allowed_base()
        emp = (user.employee_no or "").strip()
        personal_cred = await _load_personal_console_cred(
            db,
            user_id=user.id,
            cipher=self.cipher,
            expected_origin=target_origin,
        )

        if s.dify_session_endpoint.strip() and s.dify_session_secret.strip():
            if not emp:
                raise HTTPException(503, "Dify：当前门户账号缺少工号。")
            source_id = f"sess:{s.dify_session_endpoint.strip()}:{emp}:{user.authz_revision}"
        elif s.dify_sso_bridge.strip():
            if not s.dify_sso_secret:
                raise HTTPException(503, "Dify：个人单点桥密钥尚未配置。")
            if not emp:
                raise HTTPException(503, "Dify：当前门户账号缺少可信工号。")
            if urlsplit(s.dify_sso_bridge.strip()).hostname != urlsplit(self.base).hostname:
                raise HTTPException(503, "Dify：个人单点桥与平台须使用同一 Cookie 主机名。")
            source_id = f"bridge:{s.dify_sso_bridge.strip()}:{emp}:{user.authz_revision}"
        elif personal_cred is not None:
            source_id = f"cred:{personal_cred['email']}:{user.authz_revision}"
        else:
            raise HTTPException(
                503,
                "Dify：个人收藏需要单点桥或当前用户的控制台授权，不能使用共享账号代替。",
            )

        scope_hash = sha256_hex(f"{self.base}|{source_id}")[:16]
        sess_key = f"portal:upstream_sess:dify:u:{user.id}:{scope_hash}"
        lock_key = f"portal:lock:dify:u:{user.id}:{scope_hash}"

        async def _login() -> dict[str, Any]:
            if s.dify_session_endpoint.strip() and s.dify_session_secret.strip():
                return await self._login_via_session_endpoint(
                    endpoint=s.dify_session_endpoint,
                    secret=s.dify_session_secret,
                    employee=emp,
                    service=False,
                )
            if s.dify_sso_bridge.strip():
                return await self._login_via_bridge(
                    bridge=s.dify_sso_bridge,
                    secret=s.dify_sso_secret,
                    payload={"employee_no": emp, "name": user.name or emp},
                    label="个人单点登录",
                )
            assert personal_cred is not None
            return await self._login_via_password(
                personal_cred["email"], personal_cred["password"]
            )

        return await self._get_or_login(
            sess_key=sess_key,
            lock_key=lock_key,
            refresh=refresh,
            login_fn=_login,
        )

    async def console_request(
        self,
        *,
        method: str,
        path: str,
        json_body: Any = None,
        db: AsyncSession | None = None,
        personal_user: User | None = None,
        retry: bool = True,
    ) -> Any:
        """发起控制台 API 请求；遇到 401 最多重登并重试一次。"""
        self._assert_allowed_base()
        if personal_user is not None:
            assert db is not None
            sess = await self.personal_session(db=db, user=personal_user, refresh=not retry)
        else:
            sess = await self.service_session(refresh=not retry)

        headers = {"Accept": "application/json", "X-CSRF-Token": str(sess["csrf"])}
        if json_body is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"

        try:
            resp = await async_http_request(
                method=method,
                url=f"{self.base}{path}",
                headers=headers,
                json_body=json_body,
                cookies={str(k): str(v) for k, v in sess["cookies"].items()},
                timeout_seconds=10.0,
            )
        except httpx.TimeoutException as exc:
            raise HTTPException(504, "Dify 控制台响应超时。") from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, "无法连接 Dify 控制台或响应格式不正确。") from exc

        if resp.status_code == 401 and retry:
            return await self.console_request(
                method=method,
                path=path,
                json_body=json_body,
                db=db,
                personal_user=personal_user,
                retry=False,
            )
        if resp.status_code >= 400:
            raise HTTPException(502, f"Dify 控制台返回 HTTP {resp.status_code}。")
        return _json_or_502(resp, "Dify 控制台")


async def _paginate_console_rows(
    client: DifyConsoleSessionClient,
    base_path: str,
    *,
    db: AsyncSession | None = None,
    personal_user: User | None = None,
    label: str = "Dify 列表",
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    page = 1
    while True:
        page_path = str(
            httpx.URL(base_path).copy_merge_params({"page": str(page), "limit": "100"})
        )
        val = await client.console_request(
            method="GET",
            path=page_path,
            db=db,
            personal_user=personal_user,
        )
        batch = extract_source_items(val, upstream_name=label)
        for row in batch:
            if not isinstance(row, dict) or not row.get("id"):
                raise HTTPException(502, f"{label}结构不正确。")
            ident = str(row["id"])
            if ident in seen_ids:
                raise HTTPException(502, f"{label}分页未前进，未返回不完整列表。")
            seen_ids.add(ident)
            items.append(row)
        total = val.get("total") if isinstance(val, dict) else None
        has_more = val.get("has_more") if isinstance(val, dict) else None
        if has_more is False or (isinstance(total, int) and len(items) >= total):
            return items
        if has_more is not True and not isinstance(total, int):
            return items
        if not batch or page >= 100:
            raise HTTPException(502, f"{label}分页未完成，请在 Dify 核对列表。")
        page += 1


def _serialize_console_app(row: dict[str, Any], *, workspace_id: str = "") -> AgentAppResponse:
    enable_site = bool(row.get("enable_site"))
    mode = row.get("mode")
    return AgentAppResponse(
        id=str(row.get("id")),
        name=str(row.get("name") or ""),
        description=str(row.get("description") or ""),
        mode=mode,
        mode_label=str(row.get("mode_label") or DIFY_MODES.get(str(mode or ""), "")),
        icon=str(row.get("icon") or ""),
        icon_type=str(row.get("icon_type") or "emoji"),
        icon_background=str(row.get("icon_background") or ""),
        author_name=str(row.get("author_name") or ""),
        created_at=str(row.get("created_at") or ""),
        updated_at=str(row.get("updated_at") or ""),
        enable_api=bool(row.get("enable_api")),
        enable_site=enable_site,
        app_url=str(row.get("app_url") or ""),
        tags=list(row.get("tags") or []),
        model_provider=str(row.get("model_provider") or ""),
        model_name=str(row.get("model_name") or ""),
        input_count=int(row.get("input_count") or 0),
        owner=None,
        enabled=enable_site,
        visibility="workspace",
        published=bool(row.get("published")),
        is_starred=bool(row.get("is_starred")),
        creator_known=False,
        publication_known=True,
        calls=None,
        response=None,
        workspace_id=str(row.get("workspace_id") or workspace_id),
    )


async def build_dify_client(
    session: AsyncSession,
    *,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> DifyConsoleSessionClient:
    endpoints = await resolve_runtime_endpoints(session, settings)
    await release_readonly_session(session)
    return DifyConsoleSessionClient(
        base_url=endpoints.get("agent") or settings.dify_base,
        settings=settings,
        redis_helper=redis_helper,
        bypass_cache=bypass_cache,
    )


async def fetch_workspace_snapshot(
    client: DifyConsoleSessionClient,
) -> dict[str, Any]:
    ttl = client.settings.dify_cache_seconds

    async def _fetch() -> dict[str, Any]:
        async def _safe_datasets() -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
            try:
                rows = await _paginate_console_rows(
                    client, "/console/api/datasets", label="Dify 知识库列表"
                )
                return rows, None
            except HTTPException as exc:
                return [], {"status": exc.status_code, "message": str(exc.detail)}

        summary, apps_raw, ds_result, providers_res = await asyncio.gather(
            client.console_request(method="GET", path="/console/api/workspaces/current/summary"),
            _paginate_console_rows(client, "/console/api/apps", label="Dify 应用列表"),
            _safe_datasets(),
            client.console_request(
                method="GET", path="/console/api/workspaces/current/model-providers"
            ),
        )
        datasets_raw, datasets_error = ds_result
        summary_dict = summary if isinstance(summary, dict) else {}
        wid = str(summary_dict.get("id") or "")
        providers = (
            providers_res.get("data") if isinstance(providers_res, dict) else []
        ) or []

        sem = asyncio.Semaphore(6)

        async def _enrich_app(item: dict[str, Any]) -> dict[str, Any]:
            app_id = str(item.get("id"))
            async with sem:
                detail: dict[str, Any] = {}
                try:
                    raw_detail = await client.console_request(
                        method="GET", path=f"/console/api/apps/{quote(app_id, safe='')}"
                    )
                    if isinstance(raw_detail, dict):
                        detail = raw_detail
                except HTTPException:
                    detail = {}
                mode = str(item.get("mode") or detail.get("mode") or "")
                published = bool(detail.get("enable_site"))
                if mode == "workflow":
                    try:
                        pub_res = await client.console_request(
                            method="GET",
                            path=f"/console/api/apps/{quote(app_id, safe='')}/workflows/publish",
                        )
                        published = bool(pub_res)
                    except HTTPException:
                        published = False

            raw_site = detail.get("site")
            site: dict[str, Any] = raw_site if isinstance(raw_site, dict) else {}
            code = str(site.get("code") or "")
            prefix = _URL_PREFIX_MAP.get(mode, "")
            raw_mcfg = detail.get("model_config")
            model_cfg: dict[str, Any] = raw_mcfg if isinstance(raw_mcfg, dict) else {}
            raw_model = model_cfg.get("model")
            model: dict[str, Any] = raw_model if isinstance(raw_model, dict) else {}
            tags = [
                tag.get("name") if isinstance(tag, dict) else str(tag)
                for tag in (item.get("tags") or [])
            ]
            return {
                "id": app_id,
                "name": item.get("name") or detail.get("name") or "",
                "description": item.get("description") or detail.get("description") or "",
                "mode": mode,
                "mode_label": DIFY_MODES.get(mode, mode),
                "icon": item.get("icon") or "◈",
                "icon_type": item.get("icon_type") or "emoji",
                "icon_background": item.get("icon_background") or "#EAF3FF",
                "author_name": item.get("author_name") or "",
                "created_at": _dify_time(item.get("created_at")),
                "updated_at": _dify_time(item.get("updated_at")),
                "enable_api": bool(detail.get("enable_api") or item.get("enable_api")),
                "enable_site": bool(detail.get("enable_site") or item.get("enable_site")),
                "published": published,
                "is_starred": False,
                "app_url": f"{client.base}/{prefix}/{code}" if prefix and code else "",
                "tags": [str(t) for t in tags if t],
                "model_provider": model.get("provider") or "",
                "model_name": model.get("name") or "",
                "input_count": len(model_cfg.get("user_input_form") or []),
                "workspace_id": wid,
            }

        apps = await asyncio.gather(*(_enrich_app(item) for item in apps_raw))

        async def _sub_rows(
            app_id: str, suffix: str
        ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
            async with sem:
                try:
                    res = await client.console_request(
                        method="GET",
                        path=f"/console/api/apps/{quote(app_id, safe='')}{suffix}",
                    )
                    rows = res.get("data") if isinstance(res, dict) else []
                    if isinstance(rows, list):
                        return [r for r in rows if isinstance(r, dict)], None
                    return [], None
                except HTTPException as exc:
                    return [], {"status": exc.status_code, "message": str(exc.detail)}

        chat_apps = [a for a in apps if a["mode"] in ("chat", "agent-chat", "advanced-chat")]
        workflow_apps = [a for a in apps if a["mode"] == "workflow"]
        chat_batches, run_batches = await asyncio.gather(
            asyncio.gather(
                *(_sub_rows(a["id"], "/chat-conversations?page=1&limit=20") for a in chat_apps)
            ),
            asyncio.gather(
                *(_sub_rows(a["id"], "/workflow-app-logs?page=1&limit=20") for a in workflow_apps)
            ),
        )

        chat_errors = [err for _, err in chat_batches if err is not None]
        run_errors = [err for _, err in run_batches if err is not None]
        conversations = [
            {
                "id": row.get("id"),
                "app_id": app["id"],
                "app_name": app["name"],
                "name": row.get("name") or "未命名会话",
                "created_at": _dify_time(row.get("created_at")),
                "updated_at": _dify_time(row.get("updated_at")),
            }
            for app, (rows, _) in zip(chat_apps, chat_batches, strict=True)
            for row in rows
        ]
        runs = [
            {
                "id": row.get("id") or row.get("workflow_run_id"),
                "app_id": app["id"],
                "app_name": app["name"],
                "status": row.get("status") or "",
                "created_at": _dify_time(row.get("created_at")),
                "elapsed_time": row.get("elapsed_time"),
            }
            for app, (rows, _) in zip(workflow_apps, run_batches, strict=True)
            for row in rows
        ]
        datasets = [
            {
                "id": item.get("id"),
                "name": item.get("name") or "",
                "description": item.get("description") or "",
                "indexing_technique": item.get("indexing_technique") or "",
                "embedding_model": item.get("embedding_model") or "",
                "app_count": item.get("app_count"),
                "document_count": item.get("document_count") or 0,
                "word_count": item.get("word_count") or 0,
            }
            for item in datasets_raw
        ]
        return {
            "workspace": {
                "id": wid,
                "name": summary_dict.get("name") or "",
                "role": summary_dict.get("role") or "",
            },
            "apps": list(apps),
            "datasets": datasets,
            "datasets_error": datasets_error,
            "conversations": conversations,
            "conversations_error": chat_errors[0] if chat_errors else None,
            "workflow_runs": runs,
            "workflow_runs_error": run_errors[0] if run_errors else None,
            "model_ready": bool(providers),
        }

    cached: dict[str, Any] = await client.cache.get_or_fetch(
        system="dify",
        scope="platform",
        path="/console/snapshot",
        params={"base": client.base},
        ttl_seconds=ttl,
        bypass_cache=client.bypass_cache,
        fetcher=_fetch,
    )
    return cached


async def register_agent_targets(
    session: AsyncSession,
    apps: list[AgentAppResponse],
) -> dict[str, str]:
    ext_ids = list(dict.fromkeys(app.id for app in apps if app.id))
    if not ext_ids:
        return {}

    existing = list(
        (
            await session.scalars(
                select(ExternalAppRef).where(
                    ExternalAppRef.platform_code == "dify",
                    ExternalAppRef.external_id.in_(ext_ids),
                )
            )
        ).all()
    )
    targets = {row.external_id: str(row.id) for row in existing}
    missing = [eid for eid in ext_ids if eid not in targets]
    if missing:
        for eid in missing:
            try:
                async with session.begin_nested():
                    ref = ExternalAppRef(platform_code="dify", external_id=eid)
                    session.add(ref)
                    await session.flush()
                    targets[eid] = str(ref.id)
            except IntegrityError:
                pass
        if len(targets) < len(ext_ids):
            reloaded = list(
                (
                    await session.scalars(
                        select(ExternalAppRef).where(
                            ExternalAppRef.platform_code == "dify",
                            ExternalAppRef.external_id.in_(ext_ids),
                        )
                    )
                ).all()
            )
            targets = {row.external_id: str(row.id) for row in reloaded}
        await session.commit()
    return targets


def _visible_apps_from_snapshot(
    snapshot: dict[str, Any],
    *,
    query: str = "",
) -> list[AgentAppResponse]:
    q_norm = query.casefold()
    visible: list[AgentAppResponse] = []
    for row in snapshot.get("apps") or []:
        app = _serialize_console_app(row)
        app.is_starred = False
        if q_norm and q_norm not in f"{app.name}{app.description}".casefold():
            continue
        visible.append(app)
    return visible


async def fetch_agents_list(
    *,
    session: AsyncSession,
    query: AgentListQuery,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> tuple[AgentListResponse, dict[str, Any]]:
    """分页筛选智能体应用目录。"""
    if query.section not in ("published", "mine", "visible"):
        raise HTTPException(400, "智能体目录范围不正确。")
    client = await build_dify_client(
        session, settings=settings, redis_helper=redis_helper, bypass_cache=bypass_cache
    )
    snapshot = await fetch_workspace_snapshot(client)
    visible = _visible_apps_from_snapshot(snapshot, query=query.q)

    if query.section == "mine":
        filtered: list[AgentAppResponse] = []
    elif query.section == "published":
        filtered = [app for app in visible if app.enabled]
    else:
        filtered = visible

    unknown = query.section != "visible" and any(
        not (app.publication_known if query.section == "published" else app.creator_known)
        for app in visible
    )
    paged, p, s, total = slice_page_items(filtered, page=query.page, page_size=query.page_size)
    model = AgentListResponse(
        items=paged,
        page=p,
        page_size=s,
        total=None if unknown else total,
        coverage=(
            "源未提供完整创建者/发布字段，只返回明确可判定的记录。" if unknown else None
        ),
    )
    meta = build_meta(
        "dify",
        scope="authorized",
        missing=["creator_or_publication"] if unknown else None,
    )
    return model, meta


async def fetch_agent_templates(
    *,
    session: AsyncSession,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> tuple[AgentTemplatesResponse, dict[str, Any]]:
    """获取 Dify 探索推荐模板列表。"""
    client = await build_dify_client(
        session, settings=settings, redis_helper=redis_helper, bypass_cache=bypass_cache
    )
    try:
        value = await client.console_request(
            method="GET", path="/console/api/explore/apps?language=zh-Hans"
        )
    except HTTPException as exc:
        return (
            AgentTemplatesResponse(
                items=[],
                total=None,
                state="not_connected",
                scope="self",
                message=str(exc.detail),
                missing_fields=[],
            ),
            build_meta("dify", scope="authorized"),
        )
    rows = value.get("recommended_apps") if isinstance(value, dict) else None
    if not isinstance(rows, list):
        raise HTTPException(502, "Dify 模板列表结构不正确。")
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_app = row.get("app")
        app: dict[str, Any] = raw_app if isinstance(raw_app, dict) else {}
        items.append(
            AgentTemplateItemResponse(
                id=str(row.get("app_id") or app.get("id") or ""),
                name=str(app.get("name") or ""),
                mode=str(app.get("mode") or ""),
                description=str(row.get("description") or ""),
                categories=[str(c) for c in (row.get("categories") or [])],
                icon_url=str(app.get("icon_url") or ""),
                can_trial=bool(row.get("can_trial")),
            )
        )
    categories = [str(c) for c in (value.get("categories") or [])]
    return (
        AgentTemplatesResponse(items=items, categories=categories),
        build_meta("dify", scope="authorized"),
    )


def _slice_dataset_section(
    base_url: str, snapshot: dict[str, Any]
) -> AgentSectionResponse[AgentDatasetItemResponse]:
    ds_err = snapshot.get("datasets_error")
    if isinstance(ds_err, dict):
        raise HTTPException(
            int(ds_err.get("status") or 502),
            str(ds_err.get("message") or "Dify 知识库列表不可用。"),
        )
    items = [
        AgentDatasetItemResponse(
            id=row.get("id"),
            name=str(row.get("name") or ""),
            description=str(row.get("description") or ""),
            document_count=int(row.get("document_count") or 0),
            word_count=int(row.get("word_count") or 0),
            indexing_technique=str(row.get("indexing_technique") or ""),
            embedding_model=str(row.get("embedding_model") or ""),
            app_count=row.get("app_count"),
            url=_dataset_url(base_url, row.get("id")),
        )
        for row in (snapshot.get("datasets") or [])
        if isinstance(row, dict)
    ]
    return AgentSectionResponse(
        items=items,
        total=len(items),
        state="ready",
        scope="authorized",
        coverage="Dify控制台工作区知识库视图。",
    )


def _slice_conversation_section(
    snapshot: dict[str, Any]
) -> AgentSectionResponse[AgentConversationItemResponse]:
    items = [
        AgentConversationItemResponse(
            id=row.get("id"),
            app_id=str(row.get("app_id") or ""),
            app_name=str(row.get("app_name") or ""),
            name=str(row.get("name") or ""),
            created_at=str(row.get("created_at") or ""),
            updated_at=str(row.get("updated_at") or ""),
        )
        for row in (snapshot.get("conversations") or [])
        if isinstance(row, dict)
    ]
    conv_err = snapshot.get("conversations_error")
    if isinstance(conv_err, dict) and not items:
        raise HTTPException(
            int(conv_err.get("status") or 502),
            str(conv_err.get("message") or "Dify 会话列表不可用。"),
        )
    return AgentSectionResponse(
        items=items,
        total=len(items),
        state="partial" if isinstance(conv_err, dict) else "ready",
        scope="authorized",
        coverage=(
            str(conv_err.get("message") or "部分应用会话列表拉取失败。")
            if isinstance(conv_err, dict)
            else "Dify控制台工作区会话视图，不等同于当前门户用户的API会话。"
        ),
    )


def _slice_workflow_section(
    snapshot: dict[str, Any]
) -> AgentSectionResponse[AgentWorkflowRunItemResponse]:
    items = [
        AgentWorkflowRunItemResponse(
            app_id=str(row.get("app_id") or ""),
            id=row.get("id"),
            app_name=str(row.get("app_name") or ""),
            status=str(row.get("status") or ""),
            created_at=str(row.get("created_at") or ""),
            elapsed_time=row.get("elapsed_time"),
        )
        for row in (snapshot.get("workflow_runs") or [])
        if isinstance(row, dict)
    ]
    run_err = snapshot.get("workflow_runs_error")
    if isinstance(run_err, dict) and not items:
        raise HTTPException(
            int(run_err.get("status") or 502),
            str(run_err.get("message") or "Dify 运行记录不可用。"),
        )
    return AgentSectionResponse(
        items=items,
        total=len(items),
        state="partial" if isinstance(run_err, dict) else "ready",
        scope="authorized",
        coverage=(
            str(run_err.get("message") or "部分应用运行记录拉取失败。")
            if isinstance(run_err, dict)
            else "Dify控制台工作区运行记录；工作区未配置模型时通常为空。"
        ),
    )


async def fetch_agent_section(
    *,
    session: AsyncSession,
    section: str,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> AgentSubsectionResponse:
    """获取工作区知识库或会话子视图。"""
    client = await build_dify_client(
        session, settings=settings, redis_helper=redis_helper, bypass_cache=bypass_cache
    )
    snapshot = await fetch_workspace_snapshot(client)
    if section == "datasets":
        ds_sec = _slice_dataset_section(client.base, snapshot)
        return AgentSubsectionResponse(
            items=list(ds_sec.items),
            total=ds_sec.total or 0,
            state=ds_sec.state,
            scope=ds_sec.scope,
            coverage=ds_sec.coverage or "",
        )
    conv_sec = _slice_conversation_section(snapshot)
    return AgentSubsectionResponse(
        items=list(conv_sec.items),
        total=conv_sec.total or 0,
        state=conv_sec.state,
        scope=conv_sec.scope,
        coverage=conv_sec.coverage or "",
    )


async def fetch_agent_snapshot(
    *,
    session: AsyncSession,
    settings: Settings,
    redis_helper: RedisHelper,
    bypass_cache: bool = False,
) -> tuple[AgentSnapshotResponse, dict[str, Any]]:
    """收集工作区应用、知识库、会话与运行记录全量快照。"""
    client = await build_dify_client(
        session, settings=settings, redis_helper=redis_helper, bypass_cache=bypass_cache
    )
    model_ready = False
    snap_error: HTTPException | None = None
    snapshot: dict[str, Any] = {}
    try:
        snapshot = await fetch_workspace_snapshot(client)
        model_ready = bool(snapshot.get("model_ready", False))
    except HTTPException as exc:
        snap_error = exc

    async def _part(kind: str) -> Any:
        if snap_error is not None:
            raise snap_error
        if kind == "apps":
            apps = _visible_apps_from_snapshot(snapshot)
            return AgentSectionResponse(
                items=apps,
                total=len(apps),
                state="ready",
                scope="authorized",
            )
        if kind == "datasets":
            return _slice_dataset_section(client.base, snapshot)
        if kind == "conversations":
            return _slice_conversation_section(snapshot)
        return _slice_workflow_section(snapshot)

    sections = await collect_sections(
        {
            "apps": _part("apps"),
            "datasets": _part("datasets"),
            "conversations": _part("conversations"),
            "workflow_runs": _part("workflow_runs"),
        }
    )

    def _unpack_section(key: str) -> Any:
        sec = sections[key]
        if sec.state == "ready":
            return sec.data
        return make_missing_section(sec.message or "") | {"state": sec.state}

    apps_sec = _unpack_section("apps")
    datasets_sec = _unpack_section("datasets")
    convs_sec = _unpack_section("conversations")
    runs_sec = _unpack_section("workflow_runs")

    app_objs = apps_sec.items if isinstance(apps_sec, AgentSectionResponse) else []
    targets = (
        await register_agent_targets(session, app_objs)
        if isinstance(apps_sec, AgentSectionResponse) and apps_sec.state == "ready"
        else {}
    )
    gaps = [
        k
        for k, val in (
            ("apps", apps_sec),
            ("datasets", datasets_sec),
            ("conversations", convs_sec),
            ("workflow_runs", runs_sec),
        )
        if (val.state if isinstance(val, AgentSectionResponse) else val.get("state")) != "ready"
    ]
    model = AgentSnapshotResponse(
        apps=apps_sec,
        datasets=datasets_sec,
        conversations=convs_sec,
        workflow_runs=runs_sec,
        targets=targets,
        model_ready=model_ready,
        records=[],
    )
    return model, build_meta("dify", scope="authorized", missing=gaps)


async def fetch_personal_favorites(
    *,
    session: AsyncSession,
    user: User,
    settings: Settings,
    redis_helper: RedisHelper,
) -> AgentFavoritesResponse:
    """实时使用个人 Dify 会话读取收藏（绝不回退工作区共享账号）。"""
    client = await build_dify_client(
        session, settings=settings, redis_helper=redis_helper, bypass_cache=True
    )
    try:
        rows = await _paginate_console_rows(
            client,
            "/console/api/apps/starred",
            db=session,
            personal_user=user,
            label="Dify 收藏列表",
        )
    except DifyAccountMissingError:
        return AgentFavoritesResponse(items=[], targets={})

    details_map: dict[str, dict[str, Any]] = {}
    snap_key = client.cache.build_key(
        "dify", "platform", "/console/snapshot", {"base": client.base}
    )
    cached_snap = await redis_helper.get_json(snap_key)
    if isinstance(cached_snap, dict):
        for app_row in cached_snap.get("apps") or []:
            if isinstance(app_row, dict) and app_row.get("id"):
                details_map[str(app_row["id"])] = app_row

    apps: list[AgentAppResponse] = []
    for row in rows:
        merged = {**details_map.get(str(row["id"]), {}), **row, "is_starred": True}
        merged["mode_label"] = merged.get("mode_label") or DIFY_MODES.get(
            str(merged.get("mode") or ""), ""
        )
        for ts_field in ("created_at", "updated_at"):
            if isinstance(merged.get(ts_field), (int, float)):
                merged[ts_field] = _dify_time(merged[ts_field])
        apps.append(_serialize_console_app(merged))

    targets = await register_agent_targets(session, apps)
    items = [AgentFavoriteItemResponse(**app.model_dump(), agent_id=app.id) for app in apps]
    return AgentFavoritesResponse(items=items, targets=targets)


async def update_personal_favorite(
    *,
    session: AsyncSession,
    user: User,
    object_link_id: int,
    starred: bool,
    settings: Settings,
    redis_helper: RedisHelper,
    request_id: str,
    client_ip: str,
) -> AgentFavoritesResponse:
    """收藏或取消收藏 Dify 智能体应用，强校验目标可见性。"""
    ref = await session.scalar(
        select(ExternalAppRef).where(
            ExternalAppRef.id == object_link_id,
            ExternalAppRef.platform_code == "dify",
        )
    )
    if ref is None:
        raise HTTPException(404, "该应用不可收藏。")
    external_id = str(ref.external_id)

    client = await build_dify_client(
        session, settings=settings, redis_helper=redis_helper, bypass_cache=False
    )
    starred_rows = await _paginate_console_rows(
        client,
        "/console/api/apps/starred",
        db=session,
        personal_user=user,
        label="Dify 收藏列表",
    )
    currently_starred = any(str(row.get("id")) == external_id for row in starred_rows)

    visible_hit = currently_starred
    if not visible_hit:
        snap_key = client.cache.build_key(
            "dify", "platform", "/console/snapshot", {"base": client.base}
        )
        try:
            cached_snap = await redis_helper.get_json(snap_key)
        except Exception:
            cached_snap = None
        if isinstance(cached_snap, dict):
            visible_hit = any(
                isinstance(a, dict) and str(a.get("id")) == external_id
                for a in (cached_snap.get("apps") or [])
            )
    if not visible_hit:
        try:
            detail = await client.console_request(
                method="GET",
                path=f"/console/api/apps/{quote(external_id, safe='')}",
            )
            visible_hit = isinstance(detail, dict) and str(detail.get("id") or "") == external_id
        except HTTPException:
            visible_hit = False

    if not visible_hit:
        raise HTTPException(403, "应用不存在或当前用户不可访问。")

    if currently_starred != starred:
        await client.console_request(
            method="POST" if starred else "DELETE",
            path=f"/console/api/apps/{quote(external_id, safe='')}/star",
            json_body={"starred": True} if starred else None,
            db=session,
            personal_user=user,
        )

    await write_audit_log(
        session,
        actor_user_id=user.id,
        actor_name=user.name,
        action="favorites.add" if starred else "favorites.remove",
        object_type="agent",
        object_id=external_id,
        result="success",
        request_id=request_id,
        ip=client_ip,
        detail={"object_link_id": object_link_id, "starred": starred},
    )
    await session.commit()
    return await fetch_personal_favorites(
        session=session,
        user=user,
        settings=settings,
        redis_helper=redis_helper,
    )
