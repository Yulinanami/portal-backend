"""下游平台单点登录入口校验与异步授权跳转 URL 构造。"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.config import Settings
from portal.db.models import Platform


class PlatformSSOError(RuntimeError):
    """下游平台单点配置无效或上游授权接口不可用。"""


def validate_http_url(value: str, label: str = "平台") -> str:
    if not isinstance(value, str) or "\\" in value or any(ord(c) < 32 for c in value):
        raise PlatformSSOError(f"{label}的登录地址配置无效，请联系管理员。")
    try:
        parts = urlsplit(value.strip())
        _ = parts.port
    except ValueError as exc:
        raise PlatformSSOError(f"{label}的登录地址配置无效，请联系管理员。") from exc
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.fragment
    ):
        raise PlatformSSOError(f"{label}的登录地址配置无效，请联系管理员。")
    return value.strip()


def validate_entry_url(value: str, label: str = "平台") -> tuple[str, Any]:
    if not isinstance(value, str) or "\\" in value or any(ord(c) < 32 for c in value):
        raise PlatformSSOError(f"{label}登录入口配置无效，请联系管理员。")
    try:
        parsed = urlsplit(value.strip())
        _ = parsed.port
    except ValueError as exc:
        raise PlatformSSOError(f"{label}登录入口配置无效，请联系管理员。") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise PlatformSSOError(f"{label}登录入口配置无效，请联系管理员。")
    return value.strip(), parsed


async def resolve_runtime_endpoints(
    session: AsyncSession,
    settings: Settings,
) -> dict[str, str]:
    """合并 DB platforms 动态配置与静态 .env 初值，彻底取代运行期修改 os.environ。"""
    defaults = {
        "model": settings.newapi_base.strip().rstrip("/"),
        "agent": settings.dify_base.strip().rstrip("/"),
        "compute": settings.effective_aistation_base,
        "bridge": settings.oidc_issuer.strip().rstrip("/"),
        "research": settings.research_base.strip().rstrip("/"),
        "data": settings.effective_datahub_base,
    }
    rows = (
        await session.execute(select(Platform.code, Platform.base_url, Platform.entry_url))
    ).all()
    for code, base_url, entry_url in rows:
        if code in ("model", "agent", "compute", "bridge") and base_url and base_url.strip():
            defaults[code] = base_url.strip().rstrip("/")
        elif code in ("research", "data") and entry_url and entry_url.strip():
            defaults[code] = entry_url.strip().rstrip("/")
    return defaults


async def resolve_effective_issuer(
    session: AsyncSession,
    settings: Settings,
) -> str:
    """返回当前生效的外部认证身份源（OIDC 模式优先取 DB 动态 bridge，回退静态配置）。"""
    if settings.auth_mode != "oidc":
        return settings.expected_issuer
    bridge_url = await session.scalar(
        select(Platform.base_url).where(Platform.code == "bridge")
    )
    cleaned = str(bridge_url or "").strip().rstrip("/")
    return cleaned or settings.expected_issuer


def _validate_start_entry(
    base: str,
    entry: str,
    name: str,
    blocked_paths: tuple[str, ...] = (),
) -> str:
    _, origin = validate_entry_url(base, name)
    if origin.query or origin.fragment:
        raise PlatformSSOError(f"{name}基础地址不能包含查询参数或页面路由。")
    if not entry or not entry.strip():
        raise PlatformSSOError(f"{name}的 OIDC 授权入口尚未配置，请联系管理员配置后重试。")
    cleaned_entry, target = validate_entry_url(entry, name)
    if (origin.scheme, origin.netloc.lower()) != (target.scheme, target.netloc.lower()):
        raise PlatformSSOError(f"{name} OIDC 入口应由平台自身发起，请核对平台地址和入口配置。")
    blocked = {"/login", "/sign-in", "/signin", "/login.html", ""} | set(blocked_paths)
    if target.path.rstrip("/") in blocked:
        raise PlatformSSOError(
            f"请配置{name}可直接打开的 OIDC 网页入口，不能填写首页、JSON 接口或授权回调地址。"
        )
    if target.path == "/index.html" and target.fragment.rstrip("/") in {"", "/login"}:
        raise PlatformSSOError(f"当前地址是{name}普通登录页，请配置实际发起 OIDC 的网页入口。")
    forbidden_params = {"state", "nonce", "code", "session_state", "client_secret"}
    if forbidden_params & set(parse_qs(target.query)):
        raise PlatformSSOError("请配置每次新建授权状态的入口，不要填写带一次性状态或密钥的地址。")
    return cleaned_entry


def aistation_home_url(base: str) -> str:
    cleaned, origin = validate_entry_url(base, "算力平台")
    if origin.query or origin.fragment:
        raise PlatformSSOError("算力平台基础地址不能包含查询参数或页面路由。")
    return cleaned.rstrip("/") + "/index.html"


def _platform_home_url(base: str, name: str) -> str:
    cleaned, origin = validate_entry_url(base, name)
    if origin.query or origin.fragment:
        raise PlatformSSOError(f"{name}基础地址不能包含查询参数或页面路由。")
    return cleaned.rstrip("/") + "/"


async def _newapi_start_url(
    base_url: str,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
    *,
    bridge_issuer: str = "",
) -> str:
    base = validate_http_url(base_url, "模型平台").rstrip("/")
    if urlsplit(base).query:
        raise PlatformSSOError("模型平台基础地址不能包含查询参数。")
    client_id = settings.newapi_client_id.strip() or "newapi-local"
    redirect_uri = validate_http_url(
        settings.newapi_redirect.strip() or f"{base}/oauth/oidc",
        "模型平台回调",
    )
    effective_bridge = (bridge_issuer or settings.oidc_issuer).strip().rstrip("/")
    authorize_ep = validate_http_url(
        settings.bridge_authorize.strip() or f"{effective_bridge}/authorize",
        "OIDC 授权端点",
    )

    state_url = f"{base}/api/oauth/state"
    payload = {"provider": "oidc", "intent": "login"}
    try:
        if http_client is not None:
            resp = await http_client.post(
                state_url, json=payload, headers={"Accept": "application/json"}
            )
        else:
            async with httpx.AsyncClient(timeout=6.0, follow_redirects=False) as client:
                resp = await client.post(
                    state_url, json=payload, headers={"Accept": "application/json"}
                )
    except httpx.HTTPError as exc:
        raise PlatformSSOError("无法连接模型平台，请确认院网连接和平台服务状态后重试。") from exc

    if resp.status_code in (404, 405):
        return f"{base}/sign-in?sso=kick"
    if resp.status_code == 429:
        raise PlatformSSOError("模型平台登录请求过于频繁，请稍后再试。")
    if resp.status_code >= 400:
        raise PlatformSSOError(
            f"模型平台登录接口暂不可用（HTTP {resp.status_code}），请联系管理员。"
        )
    try:
        data = resp.json()
    except ValueError as exc:
        raise PlatformSSOError("模型平台登录接口返回异常，请联系管理员核对版本。") from exc
    if not isinstance(data, dict) or data.get("success") is not True:
        raise PlatformSSOError("模型平台未接受登录请求，请联系管理员检查 OIDC 配置。")

    inner = data.get("data")
    flow_token = inner.get("flow_token") if isinstance(inner, dict) else inner
    if not isinstance(flow_token, str) or not flow_token.strip():
        raise PlatformSSOError("模型平台未返回有效登录状态，请联系管理员核对接口版本。")

    parts = urlsplit(authorize_ep)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    params.update(
        client_id=client_id,
        redirect_uri=redirect_uri,
        response_type="code",
        scope="openid profile email",
        state=flow_token.strip(),
    )
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), ""))


async def _research_start_url(
    base_url: str,
    http_client: httpx.AsyncClient | None = None,
) -> str:
    cleaned, origin = validate_entry_url(base_url, "科研助手")
    if origin.query or origin.fragment:
        raise PlatformSSOError("科研助手基础地址不能包含查询参数或页面路由。")
    url = f"{cleaned.rstrip('/')}/api/v1/auth/iam/authorize"
    try:
        if http_client is not None:
            resp = await http_client.get(url, headers={"Accept": "application/json"})
        else:
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
                resp = await client.get(url, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise PlatformSSOError("无法连接科研助手的单点登录接口，请确认网络和服务状态。") from exc
    if resp.status_code >= 400:
        raise PlatformSSOError(f"科研助手单点登录接口返回 HTTP {resp.status_code}，请联系管理员。")
    try:
        value = resp.json()
    except ValueError as exc:
        raise PlatformSSOError("科研助手单点登录接口返回异常，请确认服务状态。") from exc
    data = value.get("data") if isinstance(value, dict) else None
    target = data.get("authorize_url") if isinstance(data, dict) else None
    if not isinstance(target, str) or not target.strip():
        raise PlatformSSOError("科研助手未返回统一认证地址，请联系管理员核对 SSO 配置。")
    validate_entry_url(target, "统一身份认证")
    return target.strip()


async def _dify_start_url(
    dify_base: str,
    user: dict[str, Any],
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> str:
    bridge = settings.dify_sso_bridge.strip()
    if bridge:
        secret = settings.dify_sso_secret.strip()
        if not secret:
            raise PlatformSSOError("智能体平台单点桥未配置密钥，请联系管理员。")
        cleaned_bridge, parsed_bridge = validate_entry_url(bridge, "智能体平台")
        url = f"{cleaned_bridge.rstrip('/')}/ticket"
        body = {"employee_no": str(user.get("code") or ""), "name": str(user.get("name") or "")}
        try:
            if http_client is not None:
                resp = await http_client.post(
                    url,
                    json=body,
                    headers={"X-Bridge-Secret": secret},
                )
            else:
                async with httpx.AsyncClient(timeout=45.0, follow_redirects=False) as client:
                    resp = await client.post(
                        url,
                        json=body,
                        headers={"X-Bridge-Secret": secret},
                    )
        except httpx.HTTPError as exc:
            raise PlatformSSOError("无法连接智能体平台单点桥，请稍后重试。") from exc
        if resp.status_code >= 400:
            raise PlatformSSOError(f"智能体平台单点桥返回错误：{resp.text[:200]}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise PlatformSSOError("智能体平台单点桥返回非 JSON 响应。") from exc
        data_block = payload.get("data") if isinstance(payload, dict) else None
        ticket_url = str(
            (data_block or {}).get("url") if isinstance(data_block, dict) else ""
        ).strip()
        _, parsed_target = validate_entry_url(ticket_url, "智能体平台")
        if (parsed_target.scheme, parsed_target.netloc.lower()) != (
            parsed_bridge.scheme,
            parsed_bridge.netloc.lower(),
        ):
            raise PlatformSSOError("智能体平台登录地址与单点桥不一致，请检查配置。")
        return ticket_url

    if settings.dify_sso_entry.strip():
        return _validate_start_entry(dify_base, settings.dify_sso_entry, "智能体平台")

    cleaned_base, parsed_base = validate_entry_url(dify_base, "智能体平台")
    if parsed_base.query or parsed_base.fragment:
        raise PlatformSSOError("智能体平台基础地址不能包含查询参数或页面路由。")
    login_ep = f"{cleaned_base.rstrip('/')}/console/api/enterprise/sso/oidc/login"
    try:
        if http_client is not None:
            resp = await http_client.get(login_ep, headers={"Accept": "application/json"})
        else:
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
                resp = await client.get(login_ep, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise PlatformSSOError("无法连接智能体平台的单点登录接口，请确认网络和服务状态。") from exc
    if resp.status_code >= 400:
        raise PlatformSSOError(
            f"智能体平台单点登录接口返回 HTTP {resp.status_code}，请联系管理员。"
        )
    try:
        data = resp.json()
    except ValueError as exc:
        raise PlatformSSOError("智能体平台单点登录接口返回异常。") from exc
    target = data.get("url") if isinstance(data, dict) else None
    if not isinstance(target, str) or not target.strip():
        raise PlatformSSOError("智能体平台未返回单点登录地址，请联系管理员核对 SSO 配置。")
    validate_entry_url(target, "智能体平台")
    return target.strip()


async def build_platform_authorization_url(
    platform: str,
    user: dict[str, Any],
    settings: Settings,
    endpoints: dict[str, str],
    *,
    http_client: httpx.AsyncClient | None = None,
) -> str:
    """根据当前生效配置构造对应外部平台的单点跳转地址。"""
    if platform == "newapi":
        return await _newapi_start_url(
            endpoints.get("model") or settings.newapi_base,
            settings,
            http_client=http_client,
            bridge_issuer=endpoints.get("bridge") or settings.oidc_issuer,
        )
    if platform == "aistation":
        base = endpoints.get("compute") or settings.effective_aistation_base
        return _validate_start_entry(
            base,
            settings.aistation_sso_entry,
            "算力平台",
            blocked_paths=("/api/idam/v1/sso/callback", "/api/idam/v1/sso/login/callback"),
        )
    if platform == "dify":
        return await _dify_start_url(
            endpoints.get("agent") or settings.dify_base,
            user,
            settings,
            http_client=http_client,
        )
    if platform == "research":
        base = endpoints.get("research") or settings.research_base
        return await _research_start_url(base, http_client=http_client)
    if platform == "datahub":
        base = endpoints.get("data") or settings.effective_datahub_base
        return _platform_home_url(base, "科研数据平台")
    if platform == "skillhub":
        return _platform_home_url(settings.skillhub_base, "SkillHub")
    if platform == "mcphub":
        return _platform_home_url(settings.mcphub_base, "MCPHub")
    if platform == "edu":
        return _platform_home_url(settings.edu_base, "在线教育")
    raise PlatformSSOError("未知的目标平台。")
