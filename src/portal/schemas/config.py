"""平台目录与管理员系统配置请求/响应模型。"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator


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


class EndpointsUpdate(BaseModel):
    """接入平台基础地址配置。"""

    model_config = ConfigDict(extra="ignore")

    model: str = Field(description="模型服务（NewAPI）基础地址")
    agent: str = Field(description="智能体平台（Dify）基础地址")
    compute: str = Field(description="算力平台（AIStation）基础地址")
    bridge: str = Field(description="院统一认证（OIDC）桥地址")

    @field_validator("model", "agent", "compute", "bridge")
    @classmethod
    def _validate_urls(cls, value: str) -> str:
        return _validate_optional_http_url(value)


class PortalUrlsUpdate(BaseModel):
    """门户直达子平台地址配置。"""

    model_config = ConfigDict(extra="ignore")

    assistant: str = Field(description="科研助手入口地址")
    data: str = Field(description="数据加工入口地址")

    @field_validator("assistant", "data")
    @classmethod
    def _validate_urls(cls, value: str) -> str:
        return _validate_optional_http_url(value)


class SettingsUpdate(BaseModel):
    """更新管理员系统配置请求体。"""

    model_config = ConfigDict(extra="ignore")

    endpoints: EndpointsUpdate = Field(description="外部服务基础地址配置")
    urls: PortalUrlsUpdate = Field(description="门户直达子平台地址配置")


class PlatformFeatureResponse(BaseModel):
    """平台卡片下的子功能入口。"""

    name: str = Field(description="功能名称")
    description: str = Field(description="功能说明")
    ref: str = Field(description="参考依据编号")
    url: str = Field(description="跳转地址")


class PlatformCardResponse(BaseModel):
    """应用中心与工作台展示的平台卡片。"""

    id: str = Field(description="前端平台标识")
    slug: str = Field(description="平台短标识")
    name: str = Field(description="平台名称")
    short: str = Field(description="平台简称")
    color: str = Field(description="主题色")
    summary: str = Field(description="平台简介")
    ref: str = Field(description="参考依据编号")
    state: str = Field(description="连通状态：connected / not_connected")
    url: str = Field(description="平台直达地址")
    features: list[PlatformFeatureResponse] = Field(description="已启用的子功能列表")


class FixedEndpointResponse(BaseModel):
    """管理台固定展示的外部接入端点状态项。"""

    id: str = Field(description="端点标识：model / agent / compute / bridge")
    name: str = Field(description="端点名称")
    editable: bool = Field(description="是否允许后台编辑")
    base: str = Field(description="当前生效基础地址")
    auth: str = Field(description="认证方式说明")
    state: str = Field(description="配置状态：已配置 / 未配置")


class PlatformEndpointsMapResponse(BaseModel):
    """接入平台基础地址映射。"""

    model: str = Field(description="模型服务基础地址")
    agent: str = Field(description="智能体平台基础地址")
    compute: str = Field(description="算力平台基础地址")
    bridge: str = Field(description="院 OIDC 桥基础地址")


class PortalUrlsMapResponse(BaseModel):
    """门户直达子平台地址映射。"""

    assistant: str = Field(description="科研助手直达地址")
    data: str = Field(description="数据加工直达地址")
    compute: str = Field(default="", description="算力平台入口地址")
    agent: str = Field(default="", description="智能体平台入口地址")


class SettingsResponse(BaseModel):
    """管理员系统设置快照响应。"""

    urls: PortalUrlsMapResponse = Field(description="门户直达子平台地址映射")
    features: dict[str, dict[str, str]] = Field(description="平台子功能入口地址映射")
    endpoints: PlatformEndpointsMapResponse = Field(description="接入平台基础地址映射")
    message_types: list[str] = Field(description="站内消息类型字典")
    fixed: list[FixedEndpointResponse] = Field(description="固定接入端点列表")
    row_version: int = Field(description="系统设置乐观锁版本号")
    library_revision: int = Field(description="操作文档库全局修订号")


class PlatformsResponse(BaseModel):
    """已启用平台目录与生效配置响应。"""

    items: list[PlatformCardResponse] = Field(description="已启用平台卡片列表")
    config: SettingsResponse = Field(description="当前生效的系统设置快照")
