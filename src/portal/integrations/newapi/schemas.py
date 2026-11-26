"""模型服务（NewAPI）请求体模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class CredentialIn(BaseModel):
    """个人访问令牌绑定请求。"""

    model_config = ConfigDict(extra="ignore")

    token: str


class ModelKeyIn(BaseModel):
    """新建密钥请求；名称的 50 字节上限由 service 校验。"""

    model_config = ConfigDict(extra="ignore")

    name: str
