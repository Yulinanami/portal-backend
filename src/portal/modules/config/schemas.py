"""管理员系统配置请求体模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class SettingsIn(BaseModel):
    """管理员系统配置：平台入口与门户直达地址。"""

    model_config = ConfigDict(extra="ignore")

    endpoints: dict[str, str]
    urls: dict[str, str]
