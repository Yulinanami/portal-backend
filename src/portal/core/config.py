"""统一环境变量配置与校验（替代多份 .env 与 platforms.local.json）。"""

from __future__ import annotations

import ipaddress
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import HTTPException
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

DEFAULT_INSECURE_SECRET = "replace-with-strong-random-secret-key-at-least-32-chars"

_PLATFORM_ORIGIN_ALIASES: dict[str, str] = {
    "model": "model",
    "newapi": "model",
    "agent": "agent",
    "dify": "agent",
    "compute": "compute",
    "aistation": "compute",
    "bridge": "bridge",
    "oidc": "bridge",
    "assistant": "research",
    "research": "research",
    "data": "data",
    "datahub": "data",
}


def normalize_origin(value: str | None) -> str:
    """将 HTTP/HTTPS 地址规范化为 `scheme://host[:port]`（省略默认端口）。"""
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError:
        return ""
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in ("http", "https") or not host or parsed.username or parsed.password:
        return ""
    host_fmt = f"[{host}]" if ":" in host else host
    default_port = 80 if scheme == "http" else 443
    if port is None or port == default_port:
        return f"{scheme}://{host_fmt}"
    return f"{scheme}://{host_fmt}:{port}"


class Settings(BaseSettings):
    """门户服务单一权威静态配置模型。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # 测试运行时自动屏蔽磁盘 .env，避免本地运维配置污染单测环境变量。
        if "_env_file" not in kwargs and (
            os.getenv("APP_ENV") == "test" or "PYTEST_CURRENT_TEST" in os.environ
        ):
            kwargs["_env_file"] = None
        super().__init__(*args, **kwargs)

    # --- 基础与安全 ---
    app_env: Literal["dev", "test", "prod"] = "prod"
    docs_enabled: bool = False
    portal_secret_key: str = Field(default=DEFAULT_INSECURE_SECRET)
    cookie_secure: bool = True
    allowed_origins: str = ""
    allowed_credential_origins: str = ""
    session_idle_seconds: int = Field(default=7200, ge=60, le=86400)
    session_max_age_seconds: int = Field(default=28800, ge=300, le=604800)
    log_level: str = "INFO"
    frontend_dist_dir: Path = Path("/app/frontend/dist")
    news_assets_dir: Path = Path("/app/data/news-assets")
    trusted_proxies: str = "127.0.0.1,172.16.0.0/12,10.0.0.0/8"

    # --- 数据库与 Redis ---
    database_url: str = ""
    mysql_host: str = "127.0.0.1"
    docker_mysql_host: str = "host.docker.internal"
    mysql_port: int = Field(default=3306, ge=1, le=65535)
    mysql_database: str = "portal_v2"
    mysql_user: str = "portal"
    mysql_password: str = ""
    redis_url: str = "redis://redis:6379/0"
    upstream_cache_seconds: int = Field(default=30, ge=1, le=3600)
    dify_cache_seconds: int = Field(default=60, ge=1, le=3600)
    integration_cache_seconds: int = Field(default=30, ge=1, le=3600)

    # --- 门户认证（外部 OIDC 桥 / MSSO） ---
    auth_mode: Literal["oidc", "msso"] = "oidc"
    oidc_issuer: str = "https://msso-bridge.izaas.cn"
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_redirect_uri: str = "https://127.0.0.1:8806/sso/callback"
    oidc_scopes: str = "openid profile email"

    sso_base: str = "https://officeinfo.zaas.ac.cn"
    sso_appid: str = ""
    sso_secret: str = ""
    sso_redirect_url: str = ""

    portal_bootstrap_admin: str = ""
    portal_bootstrap_reactivate: bool = False
    portal_admin_username: str = "admin"
    portal_admin_password: str = ""
    portal_job_title_fields: str = (
        "job_title_code,job_title_codes,job_title_code2,job_title_code_2,"
        "title_code,title_code2,post_code,post_code2,position_code,duty_code,job_code,"
        "titleCode,postCode,positionCode,dutyCode,jobCode,职务编号,岗位编号,职位编号"
    )

    # --- 模型服务（NewAPI） ---
    newapi_base: str = "https://llm.ai.izaas.cn"
    newapi_client_id: str = ""
    newapi_redirect: str = ""
    bridge_authorize: str = "https://msso-bridge.izaas.cn/authorize"
    newapi_admin_username: str = ""
    newapi_admin_password: str = ""
    newapi_admin_token: str = ""
    newapi_admin_user_id: str = ""
    newapi_admin_login_url: str = ""

    # --- 算力服务（AIStation） ---
    aistation_portal_base: str = ""
    aistation_base: str = "https://aist.ai.izaas.cn"
    aistation_api_base: str = "https://192.168.201.2:32002"
    aistation_svc_user: str = ""
    aistation_svc_password: str = ""
    aistation_tls_verify: bool = True
    aistation_ca_file: str = ""
    aistation_sso_entry: str = ""
    aistation_web_base: str = "https://aist.ai.izaas.cn"
    aistation_login_url: str = ""
    aistation_ppu_type: str = ""
    compute_application_oa_url: str = ""
    compute_application_template_url: str = ""
    compute_application_estimate_url: str = ""
    compute_application_commitment_url: str = ""
    compute_application_review_sla: str = ""
    compute_application_institute_sla: str = ""
    compute_application_research_sla: str = ""
    compute_application_activate_sla: str = ""

    # --- 智能体广场（Dify） ---
    dify_base: str = "https://dify.ai.izaas.cn"
    dify_sso_entry: str = ""
    dify_session_endpoint: str = "https://msso-bridge.izaas.cn/dify/session"
    dify_session_secret: str = ""
    dify_sso_bridge: str = ""
    dify_sso_secret: str = ""
    dify_service_bridge: str = ""
    dify_service_secret: str = ""
    dify_console_email: str = ""
    dify_console_password: str = ""

    # --- 科研助手 / 数据加工与扩展入口 ---
    research_base: str = "https://research.ai.izaas.cn"
    research_token: str = ""
    datahub_base: str = ""
    data_base: str = "https://datahub.ai.izaas.cn"
    datahub_token: str = ""
    datahub_sso_entry: str = ""
    skillhub_base: str = "https://skill.ai.izaas.cn"
    skillhub_sso_entry: str = ""
    mcphub_base: str = "https://mcp.ai.izaas.cn"
    edu_base: str = "https://edu.ai.izaas.cn"

    # --- 版本信息与 Elasticsearch 统一日志 ---
    app_version: str = "dev"
    git_commit: str = "unknown"
    build_time: str = ""
    release_time: str = ""
    es_enabled: bool = False
    es_url: str = "http://es:9200"
    es_index_prefix: str = "portal-app"
    es_frontend_index_prefix: str = "portal-frontend"
    portal_service: str = "portal"

    @model_validator(mode="after")
    def validate_security_constraints(self) -> Settings:
        if self.app_env == "prod":
            key = self.portal_secret_key.strip()
            if not key or key == DEFAULT_INSECURE_SECRET or len(key) < 16:
                raise ValueError(
                    "prod 环境下必须配置高强度 PORTAL_SECRET_KEY（至少 16 位）。"
                )
        if self.session_max_age_seconds < self.session_idle_seconds:
            self.session_max_age_seconds = self.session_idle_seconds
        return self

    @property
    def is_prod(self) -> bool:
        return self.app_env == "prod"

    @property
    def async_database_url(self) -> str:
        if self.database_url.strip():
            return self.database_url.strip()
        return URL.create(
            drivername="mysql+asyncmy",
            username=self.mysql_user,
            password=self.mysql_password,
            host=self.mysql_host,
            port=self.mysql_port,
            database=self.mysql_database,
            query={"charset": "utf8mb4"},
        ).render_as_string(hide_password=False)

    @property
    def allowed_origin_list(self) -> list[str]:
        return [
            item.strip().rstrip("/")
            for item in self.allowed_origins.split(",")
            if item.strip()
        ]

    @property
    def trusted_proxy_networks(
        self,
    ) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for raw in self.trusted_proxies.split(","):
            text = raw.strip()
            if not text:
                continue
            try:
                networks.append(ipaddress.ip_network(text, strict=False))
            except ValueError:
                continue
        return networks

    @property
    def expected_issuer(self) -> str:
        if self.auth_mode == "oidc":
            return self.oidc_issuer.strip().rstrip("/")
        return f"{self.sso_base.strip().rstrip('/')}/msso"

    @property
    def effective_aistation_base(self) -> str:
        return (self.aistation_portal_base or self.aistation_base).strip().rstrip("/")

    @property
    def effective_datahub_base(self) -> str:
        return (self.datahub_base or self.data_base).strip().rstrip("/")

    def allowed_origins_for(self, platform_code: str) -> set[str]:
        """返回指定平台允许接收凭据的规范化 Origin 集合（默认锁定部署配置，支持运维显式扩展）。"""
        key = platform_code.strip().lower()
        canonical = _PLATFORM_ORIGIN_ALIASES.get(key, key)
        base_map: dict[str, tuple[str, ...]] = {
            "model": (self.newapi_base,),
            "agent": (self.dify_base,),
            "compute": (
                self.effective_aistation_base,
                self.aistation_base,
                self.aistation_portal_base,
            ),
            "bridge": (self.oidc_issuer,),
            "research": (self.research_base,),
            "data": (self.effective_datahub_base, self.data_base, self.datahub_base),
        }
        allowed = {
            origin
            for raw in base_map.get(canonical, ())
            if (origin := normalize_origin(raw))
        }
        for entry in self.allowed_credential_origins.split(","):
            item = entry.strip()
            if not item:
                continue
            if "=" in item and not item.lower().startswith(("http://", "https://")):
                raw_scope, raw_url = item.split("=", 1)
                scope_key = raw_scope.strip().lower()
                scope = _PLATFORM_ORIGIN_ALIASES.get(scope_key, scope_key)
                if scope != canonical:
                    continue
                target_url = raw_url.strip()
            else:
                target_url = item
            origin = normalize_origin(target_url)
            if origin:
                allowed.add(origin)
        return allowed


def assert_allowed_credential_origin(
    url: str,
    *,
    platform_code: str,
    settings: Settings,
    label: str = "目标地址",
    status_code: int = 503,
) -> str:
    """校验凭据实际接收地址是否位于部署允许的 Origin 白名单内，返回规范化 Origin。"""
    origin = normalize_origin(url)
    allowed = settings.allowed_origins_for(platform_code)
    if not origin or origin not in allowed:
        raise HTTPException(
            status_code,
            f"{label}不在部署允许的凭据接收范围内，已拒绝保存或发送凭据。",
        )
    return origin


@lru_cache
def get_settings() -> Settings:
    """读取并缓存校验后的配置单例。"""
    return Settings()


def clear_settings_cache() -> None:
    """清理配置缓存（供测试重新注入环境变量后使用）。"""
    get_settings.cache_clear()
