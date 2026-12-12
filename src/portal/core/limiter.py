"""客户端真实 IP 解析与 slowapi 限流配置。"""

from __future__ import annotations

import ipaddress

from fastapi import Request
from limits.storage import storage_from_string
from limits.strategies import STRATEGIES
from slowapi import Limiter

from portal.core.config import Settings, get_settings


def extract_client_ip(request: Request) -> str:
    """仅当直连来源属于受信任反代网段时采信转发头，防止伪造 X-Forwarded-For 绕过限流。"""
    peer_host = request.client.host if request.client and request.client.host else ""
    if not peer_host:
        return "unknown"
    app = request.scope.get("app")
    app_state = getattr(app, "state", None)
    settings = getattr(app_state, "settings", None) or get_settings()
    try:
        peer_ip = ipaddress.ip_address(peer_host)
    except ValueError:
        return peer_host

    is_trusted = any(peer_ip in net for net in settings.trusted_proxy_networks)
    if is_trusted:
        forwarded = request.headers.get("x-forwarded-for", "").strip()
        if forwarded:
            candidate = forwarded.split(",")[0].strip()
            if candidate:
                return candidate[:45]
        real_ip = request.headers.get("x-real-ip", "").strip()
        if real_ip:
            return real_ip[:45]
    return peer_host[:45]


def configure_limiter(settings: Settings) -> None:
    """按实际生效环境配置 slowapi 存储后端。"""
    storage_uri = "memory://" if settings.app_env == "test" else settings.redis_url
    limiter._storage_uri = storage_uri  # noqa: SLF001
    storage = storage_from_string(storage_uri)
    limiter._storage = storage  # noqa: SLF001
    limiter._limiter = STRATEGIES["fixed-window"](storage)  # noqa: SLF001


limiter = Limiter(
    key_func=extract_client_ip,
    storage_uri="memory://",
    key_prefix="portal:rl",
)
