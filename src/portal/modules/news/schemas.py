"""新闻模块请求体模型（业务长度与状态机仍由 service 校验）。"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

# 前端表单会把未填写的数字/开关提交为空串，Pydantic 默认不接受，这里声明式归一。
BlankNone = BeforeValidator(lambda value: None if value == "" else value)
BlankFalse = BeforeValidator(lambda value: False if value == "" else value)

MAX_BODY_CHARS = 100_000
MAX_TITLE = 120
MAX_SUMMARY = 300
CODE_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,23}$")
NewsStatus = Literal["draft", "published", "offline"]


class NewsArticleIn(BaseModel):
    """整篇新闻的创建/更新请求。"""

    model_config = ConfigDict(extra="ignore")

    title: str
    category_code: str
    body_markdown: str
    summary: str = ""
    cover_asset_id: Annotated[int | None, BlankNone] = None
    pinned: Annotated[bool, BlankFalse] = False
    status: NewsStatus = "draft"
    published_at: str | None = None

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not (1 <= len(cleaned) <= MAX_TITLE):
            raise ValueError("请填写 1–120 字的标题。")
        return cleaned

    @field_validator("category_code")
    @classmethod
    def _strip_category_code(cls, value: str) -> str:
        return value.strip()

    @field_validator("body_markdown")
    @classmethod
    def _validate_body(cls, value: str) -> str:
        if not value.strip() or len(value) > MAX_BODY_CHARS:
            raise ValueError("正文不能为空，且不超过 100000 字符。")
        return value

    @field_validator("summary")
    @classmethod
    def _validate_summary(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) > MAX_SUMMARY:
            raise ValueError("摘要不能超过 300 字。")
        return cleaned


class NewsCategoryIn(BaseModel):
    """栏目的新增/局部更新请求；未设置的字段不会出现在 model_fields_set 中。"""

    model_config = ConfigDict(extra="ignore")

    code: str | None = None
    name: str | None = None
    sort_order: Annotated[int | None, BlankNone] = Field(default=None, ge=0, le=999)
    is_visible: Annotated[bool | None, BlankNone] = None

    @field_validator("code")
    @classmethod
    def _validate_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if cleaned and not CODE_PATTERN.match(cleaned):
            raise ValueError("栏目标识只能用小写字母、数字和连字符，2–24 位。")
        return cleaned

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not (1 <= len(cleaned) <= 20):
            raise ValueError("栏目名称需为 1–20 字。")
        return cleaned


class NewsAssetIn(BaseModel):
    """图片上传请求：Base64 内容与声明 MIME。"""

    model_config = ConfigDict(extra="ignore")

    mime: str
    data_base64: str


class NewsStatusIn(BaseModel):
    """状态流转请求。"""

    model_config = ConfigDict(extra="ignore")

    status: NewsStatus
