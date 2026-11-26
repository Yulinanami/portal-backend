"""客户端真实 IP 解析（用于 slowapi 限流与审计日志 IP 落库）。"""

from __future__ import annotations

import ipaddress

from fastapi import Request
from slowapi import Limiter

from portal.core.config import get_settings


def extract_client_ip(request: Request) -> str:
    """仅当直连来源属于受信任反代网段时采信转发头，防止伪造 X-Forwarded-For 绕过限流。"""
    peer_host = request.client.host if request.client and request.client.host else ""
    if not peer_host:
        return "unknown"
    settings = get_settings()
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


def create_limiter() -> Limiter:
    settings = get_settings()
    storage_uri = "memory://" if settings.app_env == "test" else settings.redis_url
    return Limiter(
        key_func=extract_client_ip,
        storage_uri=storage_uri,
        key_prefix="portal:rl",
    )


limiter = create_limiter()
