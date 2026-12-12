"""认证、会话与外部平台单点路由。"""

from __future__ import annotations

import secrets
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Cookie, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from portal.core.crypto import sha256_hex
from portal.core.limiter import extract_client_ip, limiter
from portal.core.responses import current_request_id, error_response, ok_envelope
from portal.database import release_readonly_session
from portal.models import Department
from portal.schemas.auth import (
    SessionPersonResponse,
    SessionResponse,
    SsoPrepareResponse,
    WhoamiResponse,
)
from portal.schemas.common import ApiResponse
from portal.services.auth.msso import MSSOError, build_msso_authorize_url, exchange_msso_claims
from portal.services.auth.oidc import AsyncOIDCClient, OIDCError, new_pkce
from portal.services.auth.service import (
    authenticate_local_admin,
    bind_sso_user,
    serialize_whoami,
    write_audit_log,
)
from portal.services.auth.session import (
    ADMIN_CSRF_COOKIE,
    SESSION_COOKIE,
    AppSettings,
    CacheRedis,
    CurrentUser,
    DBSession,
    OptionalAuth,
    create_portal_session,
    revoke_portal_session,
)
from portal.services.auth.sso_platforms import (
    PlatformSSOError,
    aistation_home_url,
    build_platform_authorization_url,
    resolve_runtime_endpoints,
)
from portal.services.auth.templates import (
    PLATFORM_DISPLAY_NAMES,
    get_sso_asset,
    render_admin_login_page,
    render_error_page,
    render_platform_login_page,
    render_start_page,
)

router = APIRouter(tags=["auth"])

WORKBENCH_URL = "/#services/all"
_ADMIN_FAIL_LIMIT = 5
_ADMIN_FAIL_WINDOW = 300


def _callback_url(request: Request, settings: AppSettings) -> str:
    configured = (
        settings.oidc_redirect_uri.strip()
        if settings.auth_mode == "oidc"
        else settings.sso_redirect_url.strip()
    )
    if configured:
        return configured
    return f"{str(request.base_url).rstrip('/')}/sso/callback"


def _error_html(message: str, status_code: int = 400) -> HTMLResponse:
    return HTMLResponse(
        render_error_page(message),
        status_code=status_code,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


def _admin_login_response(
    settings: AppSettings,
    *,
    message: str = "",
    username: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    csrf = secrets.token_urlsafe(32)
    resp = HTMLResponse(
        render_admin_login_page(message=message, username=username, csrf=csrf),
        status_code=status_code,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
    resp.set_cookie(
        ADMIN_CSRF_COOKIE,
        csrf,
        max_age=600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )
    return resp


def _fail_limit_key(ip: str, username: str) -> str:
    return f"portal:rl:admin_fail:{ip}:{sha256_hex(username.strip().lower())}"


@router.get("/login")
@router.get("/login.html")
async def login_redirect() -> RedirectResponse:
    return RedirectResponse("/start", status_code=302)


@router.get("/start")
async def start_page(settings: AppSettings) -> HTMLResponse:
    return HTMLResponse(
        render_start_page(settings.sso_base),
        headers={"Cache-Control": "no-store"},
    )


@router.get("/go")
async def go_sso() -> RedirectResponse:
    return RedirectResponse("/sso/begin", status_code=302)


@router.get("/admin-login")
async def admin_login_get(settings: AppSettings) -> HTMLResponse:
    return _admin_login_response(settings)


@router.post("/admin-login")
@limiter.limit("30/minute")
async def admin_login_post(
    request: Request,
    db: DBSession,
    redis_helper: CacheRedis,
    settings: AppSettings,
    username: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    csrf: Annotated[str, Form(alias="_csrf")] = "",
    cookie_csrf: Annotated[str, Cookie(alias=ADMIN_CSRF_COOKIE)] = "",
) -> Response:
    username = username.strip()
    if not csrf or not cookie_csrf or not secrets.compare_digest(csrf, cookie_csrf):
        return _admin_login_response(
            settings,
            message="登录表单已过期，请返回重试。",
            username=username,
            status_code=400,
        )

    client_ip = extract_client_ip(request)
    fail_key = _fail_limit_key(client_ip, username)
    fail_count_raw = await redis_helper.client.get(fail_key)
    if fail_count_raw is not None and int(fail_count_raw) >= _ADMIN_FAIL_LIMIT:
        structlog.get_logger("portal.auth").warning(
            "admin_login_locked", username=username[:128], client_ip=client_ip
        )
        return _admin_login_response(
            settings,
            message="尝试次数过多，请 5 分钟后再试。",
            username=username,
            status_code=429,
        )

    user = await authenticate_local_admin(db, username, password)
    if user is None:
        fail_count = await redis_helper.client.incr(fail_key)
        await redis_helper.client.expire(fail_key, _ADMIN_FAIL_WINDOW, nx=True)
        structlog.get_logger("portal.auth").warning(
            "admin_login_failed",
            username=username[:128],
            client_ip=client_ip,
            fail_count=fail_count,
        )
        await write_audit_log(
            db,
            actor_user_id=None,
            actor_name=None,
            action="login.failed",
            object_type="portal_user",
            object_id=username[:128],
            result="failed",
            request_id=current_request_id(),
            ip=client_ip,
            detail={"method": "password", "username": username},
        )
        await db.commit()
        return _admin_login_response(
            settings,
            message="账号或密码不正确。",
            username=username,
            status_code=401,
        )

    await redis_helper.delete(fail_key)
    raw_token, _ = await create_portal_session(redis_helper, user=user, settings=settings)
    await write_audit_log(
        db,
        actor_user_id=user.id,
        actor_name=user.name,
        action="login.success",
        object_type="portal_user",
        object_id=user.id,
        result="success",
        request_id=current_request_id(),
        ip=client_ip,
        detail={"method": "password", "role": user.role_code},
    )
    await db.commit()
    structlog.get_logger("portal.auth").info(
        "admin_login_success", user_id=int(user.id), role=user.role_code
    )

    resp = RedirectResponse("/", status_code=302)
    resp.set_cookie(
        SESSION_COOKIE,
        raw_token,
        max_age=settings.session_max_age_seconds,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )
    resp.delete_cookie(ADMIN_CSRF_COOKIE)
    resp.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    return resp


@router.get("/sso/begin")
async def sso_begin(
    request: Request,
    db: DBSession,
    redis_helper: CacheRedis,
    settings: AppSettings,
) -> Response:
    state = secrets.token_urlsafe(32)
    browser = secrets.token_urlsafe(32)
    redirect_uri = _callback_url(request, settings)
    payload: dict[str, Any] = {"mode": settings.auth_mode, "redirect": redirect_uri}

    endpoints = await resolve_runtime_endpoints(db, settings)
    await release_readonly_session(db)
    bridge_issuer = endpoints.get("bridge") or settings.oidc_issuer

    if settings.auth_mode == "oidc":
        verifier, challenge = new_pkce()
        nonce = secrets.token_urlsafe(32)
        payload.update(verifier=verifier, nonce=nonce, issuer=bridge_issuer)
        oidc_client = AsyncOIDCClient(settings, redis_helper)
        try:
            target = await oidc_client.authorize_url(
                state=state,
                nonce=nonce,
                challenge=challenge,
                redirect_uri=redirect_uri,
                issuer_override=bridge_issuer,
            )
        except OIDCError as exc:
            structlog.get_logger("portal.auth").error(
                "oidc_authorize_failed", issuer=bridge_issuer, error=str(exc)
            )
            return _error_html("暂时无法连接 OIDC 身份源，请检查统一认证配置。", 503)
    elif settings.auth_mode == "msso":
        try:
            target = build_msso_authorize_url(settings, redirect_uri=redirect_uri, state=state)
        except MSSOError as exc:
            structlog.get_logger("portal.auth").error("msso_authorize_failed", error=str(exc))
            return _error_html(str(exc), 503)
    else:
        return _error_html("AUTH_MODE 必须是 msso 或 oidc。", 503)

    state_hash = sha256_hex(state)
    await redis_helper.set_json(
        f"portal:login_state:{state_hash}",
        {"browser_hash": sha256_hex(browser), "payload": payload},
        ttl_seconds=600,
    )
    resp = RedirectResponse(target, status_code=302)
    resp.set_cookie(
        f"portal_state_{state_hash[:16]}",
        browser,
        max_age=600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )
    resp.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    return resp


@router.get("/sso/callback")
@router.get("/auth/callback")
async def sso_callback(
    request: Request,
    db: DBSession,
    redis_helper: CacheRedis,
    settings: AppSettings,
    code: str = "",
    state: str = "",
) -> Response:
    if not code or not state:
        return _error_html("缺少授权码或登录状态，请从门户重新登录。")

    state_hash = sha256_hex(state)
    cookie_name = f"portal_state_{state_hash[:16]}"
    stored = await redis_helper.getdel_json(f"portal:login_state:{state_hash}")
    browser_cookie = request.cookies.get(cookie_name, "")
    if not isinstance(stored, dict) or not secrets.compare_digest(
        str(stored.get("browser_hash") or ""),
        sha256_hex(browser_cookie),
    ):
        return _error_html("登录状态校验失败或已使用，请从门户重新登录。")

    payload = stored.get("payload") or {}
    auth_mode = str(payload.get("mode") or settings.auth_mode)
    client_ip = extract_client_ip(request)

    try:
        if auth_mode == "oidc":
            issuer_override = str(payload.get("issuer") or settings.oidc_issuer)
            oidc_client = AsyncOIDCClient(settings, redis_helper)
            tokens = await oidc_client.exchange_code(
                code=code,
                verifier=str(payload["verifier"]),
                redirect_uri=str(payload["redirect"]),
                issuer_override=issuer_override,
            )
            claims = await oidc_client.verify_id_token(
                id_token=str(tokens["id_token"]),
                nonce=str(payload["nonce"]),
                issuer_override=issuer_override,
            )
        else:
            claims = await exchange_msso_claims(settings, code=code)
    except Exception as exc:
        structlog.get_logger("portal.auth").error(
            "sso_callback_exchange_failed", auth_mode=auth_mode, exc_info=exc
        )
        return _error_html("身份验证失败，请重新登录；若持续失败，请检查身份源与回调配置。", 502)

    try:
        user = await bind_sso_user(db, auth_type=auth_mode, claims=claims, settings=settings)
    except HTTPException as exc:
        await write_audit_log(
            db,
            actor_user_id=None,
            actor_name=None,
            action="login.failed",
            object_type="portal_user",
            object_id=str(claims.get("employee") or "")[:128],
            result="failed",
            request_id=current_request_id(),
            ip=client_ip,
            detail={"issuer": claims.get("issuer") or "", "message": str(exc.detail)},
        )
        await db.commit()
        return _error_html(str(exc.detail), exc.status_code)

    raw_token, _ = await create_portal_session(redis_helper, user=user, settings=settings)
    await write_audit_log(
        db,
        actor_user_id=user.id,
        actor_name=user.name,
        action="login.success",
        object_type="portal_user",
        object_id=user.id,
        result="success",
        request_id=current_request_id(),
        ip=client_ip,
        detail={"method": auth_mode, "role": user.role_code},
    )
    await db.commit()

    resp = RedirectResponse(WORKBENCH_URL, status_code=302)
    resp.set_cookie(
        SESSION_COOKIE,
        raw_token,
        max_age=settings.session_max_age_seconds,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )
    resp.delete_cookie(cookie_name)
    resp.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    return resp


@router.get("/logout")
async def logout(
    redis_helper: CacheRedis,
    session_token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> RedirectResponse:
    await revoke_portal_session(redis_helper, session_token)
    resp = RedirectResponse("/", status_code=302)
    resp.delete_cookie(SESSION_COOKIE)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.get("/api/whoami", response_model=WhoamiResponse)
async def whoami(
    response: Response,
    auth: CurrentUser,
    db: DBSession,
) -> WhoamiResponse:
    dept_name = ""
    if auth.user.department_id is not None:
        dept = await db.scalar(
            select(Department.name).where(Department.id == auth.user.department_id)
        )
        dept_name = dept or ""
    response.headers["Cache-Control"] = "no-store"
    return serialize_whoami(auth.user, department_name=dept_name)


@router.get("/api/v1/session", response_model=ApiResponse[SessionResponse])
async def session_info(
    response: Response,
    auth: CurrentUser,
) -> ApiResponse[SessionResponse]:
    person = SessionPersonResponse(
        **auth.person.model_dump(),
        unit=auth.person.group or auth.person.department or "",
    )
    data = SessionResponse(
        person=person,
        csrf_token=str(auth.session.get("csrf_token", "")),
        mode="authenticated",
        role_code=auth.user.role_code,
    )
    return ok_envelope(response, data)


@router.get("/sso-assets/{name}")
async def sso_asset(name: str) -> Response:
    asset = get_sso_asset(name)
    if asset is None:
        raise HTTPException(404)
    content, media_type = asset
    return Response(content, media_type=media_type)


@router.get("/sso/launch")
async def sso_launch(
    auth: OptionalAuth,
    db: DBSession,
    settings: AppSettings,
    platform: str = "newapi",
    mode: str = "",
) -> Response:
    if platform not in PLATFORM_DISPLAY_NAMES:
        raise HTTPException(404)
    if auth is None:
        return RedirectResponse("/login", status_code=302)

    endpoints = await resolve_runtime_endpoints(db, settings)
    await release_readonly_session(db)
    if platform == "aistation" and mode == "home":
        try:
            home = aistation_home_url(endpoints.get("compute") or settings.effective_aistation_base)
            return RedirectResponse(
                home,
                status_code=302,
                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
            )
        except PlatformSSOError:
            pass

    try:
        target = await build_platform_authorization_url(platform, auth.person, settings, endpoints)
    except PlatformSSOError as exc:
        if platform == "aistation":
            return HTMLResponse(
                render_platform_login_page(platform, "/v2.html#services/all"),
                headers={"Cache-Control": "no-store"},
            )
        return _error_html(str(exc), 503)

    return RedirectResponse(
        target,
        status_code=302,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.get("/sso/{platform}/prepare", response_model=ApiResponse[SsoPrepareResponse])
async def prepare_platform_sso(
    platform: str,
    response: Response,
    auth: OptionalAuth,
    db: DBSession,
    settings: AppSettings,
) -> ApiResponse[SsoPrepareResponse] | Response:
    if platform not in PLATFORM_DISPLAY_NAMES:
        raise HTTPException(404)
    if auth is None:
        return error_response(
            code="UNAUTHENTICATED",
            message="请先登录门户。",
            status_code=401,
            data={"login_url": "/login"},
        )
    endpoints = await resolve_runtime_endpoints(db, settings)
    await release_readonly_session(db)
    try:
        target = await build_platform_authorization_url(platform, auth.person, settings, endpoints)
    except PlatformSSOError as exc:
        return error_response(
            code="PLATFORM_SSO_UNAVAILABLE",
            message=str(exc),
            status_code=503,
        )
    return ok_envelope(response, SsoPrepareResponse(authorization_url=target))


@router.get("/sso/research")
@router.get("/apps/research", include_in_schema=False)
async def research_entry() -> RedirectResponse:
    return RedirectResponse("/sso/launch?platform=research", status_code=302)


@router.get("/sso/datahub")
async def datahub_entry(db: DBSession, settings: AppSettings) -> RedirectResponse:
    configured = settings.datahub_sso_entry.strip()
    if not configured:
        endpoints = await resolve_runtime_endpoints(db, settings)
        base = endpoints.get("data") or settings.effective_datahub_base
        configured = f"{base.rstrip('/')}/api/v1/auth/oidc/login"
    return RedirectResponse(configured, status_code=302)


@router.get("/sso/skillhub")
async def skillhub_entry(settings: AppSettings) -> RedirectResponse:
    target = (
        settings.skillhub_sso_entry.strip()
        or f"{settings.skillhub_base.strip().rstrip('/')}/oauth2/authorization/oidc"
    )
    return RedirectResponse(target, status_code=302, headers={"Cache-Control": "no-store"})


@router.get("/sso/mcphub")
async def mcphub_entry(settings: AppSettings) -> RedirectResponse:
    target = f"{settings.mcphub_base.strip().rstrip('/')}/auto-oidc.html"
    return RedirectResponse(target, status_code=302, headers={"Cache-Control": "no-store"})


@router.get("/sso/edu")
async def edu_entry(settings: AppSettings) -> RedirectResponse:
    target = f"{settings.edu_base.strip().rstrip('/')}/api/api/v1/auth/oidc/login"
    return RedirectResponse(target, status_code=302, headers={"Cache-Control": "no-store"})


@router.get("/sso/newapi")
@router.get("/sso/aistation")
@router.get("/sso/dify")
@router.get("/apps/agentlab")
@router.get("/apps/newapi")
@router.get("/apps/aist")
@router.get("/apps/aistation")
@router.get("/apps/dify")
async def platform_alias(request: Request) -> RedirectResponse:
    tail = request.url.path.rsplit("/", 1)[1]
    mapped = {"agentlab": "dify", "aist": "aistation"}.get(tail, tail)
    return RedirectResponse(f"/sso/launch?platform={mapped}", status_code=302)
