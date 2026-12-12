"""中心概况请求与响应模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

MAX_INTRO_CHARS = 20_000
MAX_ORG_CHARS = 50_000


class AboutUpdate(BaseModel):
    """更新中心概况请求体。"""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    intro_markdown: str = Field(
        min_length=1, max_length=MAX_INTRO_CHARS, description="中心简介 Markdown 正文，不能为空"
    )
    org_markdown: str = Field(
        default="", max_length=MAX_ORG_CHARS, description="组织架构 Markdown 正文"
    )


class AboutResponse(BaseModel):
    """中心概况读取与保存响应。"""

    intro_markdown: str = Field(description="中心简介 Markdown 正文")
    org_markdown: str = Field(description="组织架构 Markdown 正文")
    updated_at: str = Field(description="最近更新时间（北京时间）")
    row_version: int = Field(description="乐观锁版本号")
