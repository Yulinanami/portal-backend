"""Origin/Referer 白名单、CSRF、站内跳转白名单与乐观锁版本解析。"""

from __future__ import annotations

import secrets
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from portal.core.config import get_settings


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
    return {f"{proto}://{host}", f"{request.url.scheme}://{host}"}


def check_origin(request: Request) -> None:
    """写请求强制校验 Origin/Referer；生产环境两者均缺时直接拒绝。"""
    settings = get_settings()
    allowed = {o.rstrip("/") for o in settings.allowed_origin_list} | _self_origins(request)

    origin = request.headers.get("origin")
    if origin:
        if origin.rstrip("/") not in allowed:
            raise HTTPException(403, "请求来源不被允许。")
        return

    referer = request.headers.get("referer")
    if referer:
        parts = urlsplit(referer)
        if parts.scheme and parts.netloc and f"{parts.scheme}://{parts.netloc}" in allowed:
            return
        raise HTTPException(403, "请求来源不被允许。")

    if settings.is_prod:
        raise HTTPException(403, "缺少请求来源头（Origin/Referer）。")


def check_csrf(request: Request, expected_csrf: str) -> None:
    """校验写请求头 X-CSRF-Token。"""
    header = request.headers.get("x-csrf-token", "")
    if not expected_csrf or not header or not secrets.compare_digest(header, expected_csrf):
        raise HTTPException(403, "CSRF 校验失败，请刷新页面后重试。")


def parse_if_match(request: Request, body_version: int | None = None) -> int | None:
    """优先提取请求头 If-Match，兼容部分页面从 JSON 体传入预期版本号。"""
    header = request.headers.get("if-match")
    if header is not None:
        cleaned = header.strip().strip('"').removeprefix("W/").strip('"')
        if cleaned.isdigit():
            return int(cleaned)
        raise HTTPException(428, "数据版本格式不正确，请刷新后重新提交。")
    if body_version is not None:
        return int(body_version)
    return None


def assert_version(current: int, expected: int | None) -> None:
    """校验乐观锁版本（缺失回 428，冲突回 409）。"""
    if expected is None:
        raise HTTPException(428, "请刷新后重新提交，缺少数据版本。")
    if int(current) != int(expected):
        raise HTTPException(409, "内容已被其他人修改，请刷新后重新编辑。")
