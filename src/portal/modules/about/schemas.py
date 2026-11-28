"""中心概况请求体模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_INTRO_CHARS = 20_000
MAX_ORG_CHARS = 50_000


class AboutIn(BaseModel):
    """中心概况正文（Markdown）。"""

    model_config = ConfigDict(extra="ignore")

    intro_markdown: str = Field(default="", max_length=MAX_INTRO_CHARS)
    org_markdown: str = Field(default="", max_length=MAX_ORG_CHARS)

    @field_validator("intro_markdown")
    @classmethod
    def _require_non_empty_intro(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("中心概况简介不能为空。")
        return value
