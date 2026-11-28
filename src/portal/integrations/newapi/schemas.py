"""模型服务（NewAPI）请求体模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class CredentialIn(BaseModel):
    """个人访问令牌绑定请求；128 长度上限由 service 校验。"""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    token: str = Field(min_length=1)


class ModelKeyIn(BaseModel):
    """新建密钥请求；名称的 50 字节上限由 service 校验。"""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=1)
