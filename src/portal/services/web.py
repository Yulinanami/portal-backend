"""前端引导数据组装与 Vue HTML 壳注入。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import orjson
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from portal.core.config import Settings
from portal.core.constants import LEGACY_EXTENSIONS, NAVIGATION_ITEMS, RESEARCH_CAPABILITIES
from portal.core.redis import RedisHelper
from portal.database import CST, cst_today_str
from portal.models import Department
from portal.schemas.auth import SessionPersonResponse
from portal.schemas.web import FrontendBootstrapDataResponse, FrontendBootstrapResponse
from portal.services.auth.service import serialize_whoami
from portal.services.auth.session import AuthContext
from portal.services.auth.sso_platforms import resolve_runtime_endpoints
from portal.services.config import build_config_and_platforms


def _safe_json_for_html(obj: Any) -> str:
    return orjson.dumps(obj).decode("utf-8").replace("<", "\\u003c")


async def build_bootstrap_payload(
    *,
    auth: AuthContext,
    session: AsyncSession,
    settings: Settings,
    redis_helper: RedisHelper,
) -> FrontendBootstrapResponse:
    """返回对齐前端 App 期待结构的真实登录态、平台清单与空业务数组占位。"""
    dept_name = ""
    if auth.user.department_id is not None:
        dept = await session.scalar(
            select(Department.name).where(Department.id == auth.user.department_id)
        )
        dept_name = dept or ""

    identity = serialize_whoami(auth.user, department_name=dept_name)
    identity.id = auth.person.id
    _, platform_cards = await build_config_and_platforms(session, settings, redis_helper)
    endpoints = await resolve_runtime_endpoints(session, settings)

    newapi_base = endpoints.get("model") or settings.newapi_base.strip().rstrip("/")
    newapi_login = f"{newapi_base}/sign-in" if newapi_base else ""

    aistation_login = settings.aistation_login_url.strip()
    if not aistation_login:
        web_base = (
            settings.aistation_web_base.strip() or endpoints.get("compute") or ""
        ).rstrip("/")
        aistation_login = f"{web_base}/index.html#/login" if web_base else ""

    today_str = cst_today_str()
    updated_at_str = datetime.now(CST).strftime("%Y-%m-%d %H:%M +08:00")
    person_view = SessionPersonResponse(
        **auth.person.model_dump(),
        unit=auth.person.group or auth.person.department or "",
    )

    data = FrontendBootstrapDataResponse(
        version="3.6",
        asof=today_str,
        updated_at=updated_at_str,
        person=person_view,
        platforms=platform_cards,
        legacy=list(LEGACY_EXTENSIONS),
        navigation=list(NAVIGATION_ITEMS),
        research_capabilities=list(RESEARCH_CAPABILITIES),
        newapi_login=newapi_login,
        aistation_login=aistation_login,
        newapi={},
        aistation={},
        records=[],
        bills=[],
        people=[],
        models=[],
        model_usage=[],
        model_logs=[],
        demo_keys=[],
        compute_jobs=[],
        compute_services=[],
        datasets=[],
        snapshots=[],
        activities=[],
        manuals=[],
        messages=[],
        operation_logs=[],
        agents=[],
        research_papers=[],
        knowledge_pages=[],
        research_snapshots=[],
        research_usage=[],
    )
    return FrontendBootstrapResponse(identity=identity, data=data)


def inject_boot_into_html(
    html_text: str,
    boot: FrontendBootstrapResponse | None,
    *,
    is_console: bool,
) -> str:
    """将当前登录会话引导数据安全注入前端 HTML 头部。"""
    if boot is not None:
        identity_js = _safe_json_for_html(boot.identity.model_dump())
        data_js = _safe_json_for_html(boot.data.model_dump())
        script = (
            f"<script>window.PORTAL_AUTH_USER={identity_js};"
            'window.PORTAL_MODE="static";window.PORTAL_BACKEND=true;'
            f"window.PORTAL_DATA={data_js};</script>"
        )
        return html_text.replace("<head>", f"<head>{script}", 1)
    if is_console:
        return html_text.replace(
            "<head>",
            "<head><script>window.PORTAL_AUTH_USER=null;</script>",
            1,
        )
    return html_text
