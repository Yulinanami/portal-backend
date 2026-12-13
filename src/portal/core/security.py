"""Origin/Referer 白名单、CSRF、站内跳转白名单与乐观锁版本解析。"""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request

from portal.core.config import get_settings, normalize_origin


def clean_email(value: str | None) -> str:
    """清洗常见空占位邮箱值为空串，避免入库/校验污染。"""
    text = str(value or "").strip()
    if text.casefold() in {"", "null", "none", "nil", "undefined", "nan", "-"}:
        return ""
    return text


def safe_return_to(value: str | None, default: str = "/") -> str:
    """只允许站内绝对路径，拦截 //evil.com、javascript:、反斜杠与控制字符。"""
    if not value:
        return default
    if not value.startswith("/") or value.startswith("//"):
        return default
    if "\\" in value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return default
    return value


def _self_origins(request: Request) -> set[str]:
    host = request.headers.get("host", "").strip()
    if not host:
        return set()
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip() or request.url.scheme
    return {
        origin
        for candidate in (f"{proto}://{host}", f"{request.url.scheme}://{host}")
        if (origin := normalize_origin(candidate))
    }


def check_origin(request: Request) -> None:
    """写请求强制校验 Origin/Referer；生产环境两者均缺时直接拒绝。"""
    app = request.scope.get("app")
    app_state = getattr(app, "state", None)
    settings = getattr(app_state, "settings", None) or get_settings()
    allowed = {
        norm for raw in settings.allowed_origin_list if (norm := normalize_origin(raw))
    } | _self_origins(request)

    origin_header = request.headers.get("origin")
    if origin_header:
        norm_origin = normalize_origin(origin_header)
        if not norm_origin or norm_origin not in allowed:
            raise HTTPException(403, "请求来源不被允许。")
        return

    referer = request.headers.get("referer")
    if referer:
        norm_referer = normalize_origin(referer)
        if norm_referer and norm_referer in allowed:
            return
        raise HTTPException(403, "请求来源不被允许。")

    if settings.is_prod:
        raise HTTPException(403, "缺少请求来源头（Origin/Referer）。")


def check_csrf(request: Request, expected_csrf: str) -> None:
    """校验写请求头 X-CSRF-Token。"""
    header = request.headers.get("x-csrf-token", "")
    if not expected_csrf or not header or not secrets.compare_digest(header, expected_csrf):
        raise HTTPException(403, "CSRF 校验失败，请刷新页面后重试。")


def parse_if_match_header(header: str | None, body_version: int | None = None) -> int | None:
    """优先提取请求头 If-Match，兼容部分页面从 JSON 体传入预期版本号。"""
    if header is not None:
        cleaned = header.strip().strip('"').removeprefix("W/").strip('"')
        if cleaned.isdigit():
            return int(cleaned)
        raise HTTPException(428, "数据版本格式不正确，请刷新后重新提交。")
    if body_version is not None:
        return int(body_version)
    return None


def get_if_match_version(
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> int | None:
    """FastAPI 依赖：提取并校验请求头 If-Match 乐观锁版本号。"""
    return parse_if_match_header(if_match)


ExpectedVersion = Annotated[int | None, Depends(get_if_match_version)]


def assert_version(current: int, expected: int | None) -> None:
    """校验乐观锁版本（缺失回 428，冲突回 409）。"""
    if expected is None:
        raise HTTPException(428, "请刷新后重新提交，缺少数据版本。")
    if int(current) != int(expected):
        raise HTTPException(409, "内容已被其他人修改，请刷新后重新编辑。")
