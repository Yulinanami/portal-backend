"""管理员系统配置请求体模型。"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, field_validator


def _validate_optional_http_url(value: str) -> str:
    if len(value) > 2048:
        raise ValueError("入口地址不能超过 2048 字符。")
    cleaned = value.strip()
    if not cleaned:
        return ""
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("入口必须是完整 HTTP/HTTPS 地址。") from exc
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or re.search(r"[\x00-\x20\x7f]", cleaned)
    ):
        raise ValueError("入口必须是完整 HTTP/HTTPS 地址。")
    return cleaned


class EndpointsIn(BaseModel):
    """接入平台基础地址配置。"""

    model_config = ConfigDict(extra="ignore")

    model: str
    agent: str
    compute: str
    bridge: str

    @field_validator("model", "agent", "compute", "bridge")
    @classmethod
    def _validate_urls(cls, value: str) -> str:
        return _validate_optional_http_url(value)


class PortalUrlsIn(BaseModel):
    """门户直达子平台地址配置。"""

    model_config = ConfigDict(extra="ignore")

    assistant: str
    data: str

    @field_validator("assistant", "data")
    @classmethod
    def _validate_urls(cls, value: str) -> str:
        return _validate_optional_http_url(value)


class SettingsIn(BaseModel):
    """管理员系统配置：平台入口与门户直达地址。"""

    model_config = ConfigDict(extra="ignore")

    endpoints: EndpointsIn
    urls: PortalUrlsIn
