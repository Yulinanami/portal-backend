"""新闻模块请求体模型（业务长度与状态机仍由 service 校验）。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator


def _empty_to(value: Any, fallback: Any) -> Any:
    """前端表单常把未选中的开关提交为空串，Pydantic 不接受，这里统一归一。"""
    if isinstance(value, str) and not value.strip():
        return fallback
    return value


class NewsArticleIn(BaseModel):
    """整篇新闻的创建/更新请求。"""

    model_config = ConfigDict(extra="ignore")

    title: str
    category_code: str
    body_markdown: str
    summary: str = ""
    cover_asset_id: int | None = None
    pinned: bool = False
    status: str = "draft"
    published_at: str | None = None

    @field_validator("cover_asset_id", mode="before")
    @classmethod
    def _normalize_cover(cls, value: Any) -> Any:
        return _empty_to(None if value == 0 else value, None)

    @field_validator("pinned", mode="before")
    @classmethod
    def _normalize_pinned(cls, value: Any) -> Any:
        return _empty_to(value, False)

    @field_validator("summary", "status", "title", "category_code", mode="before")
    @classmethod
    def _none_to_empty(cls, value: Any) -> Any:
        return "" if value is None else value


class NewsCategoryIn(BaseModel):
    """栏目的新增/局部更新请求；未设置的字段不会出现在 dump 结果中。"""

    model_config = ConfigDict(extra="ignore")

    code: str | None = None
    name: str | None = None
    sort_order: int | None = None
    is_visible: bool | None = None

    @field_validator("sort_order", "is_visible", mode="before")
    @classmethod
    def _blank_to_none(cls, value: Any) -> Any:
        return _empty_to(value, None)


class NewsAssetIn(BaseModel):
    """图片上传请求：Base64 内容与声明 MIME。"""

    model_config = ConfigDict(extra="ignore")

    mime: str
    data_base64: str


class NewsStatusIn(BaseModel):
    """状态流转请求。"""

    model_config = ConfigDict(extra="ignore")

    status: str
