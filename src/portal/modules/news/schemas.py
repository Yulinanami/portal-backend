"""新闻模块请求体模型（业务长度与状态机仍由 service 校验）。"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict

# 前端表单会把未填写的数字/开关提交为空串，Pydantic 默认不接受，这里声明式归一。
BlankNone = BeforeValidator(lambda value: None if value == "" else value)
BlankFalse = BeforeValidator(lambda value: False if value == "" else value)


class NewsArticleIn(BaseModel):
    """整篇新闻的创建/更新请求。"""

    model_config = ConfigDict(extra="ignore")

    title: str
    category_code: str
    body_markdown: str
    summary: str = ""
    cover_asset_id: Annotated[int | None, BlankNone] = None
    pinned: Annotated[bool, BlankFalse] = False
    status: str = "draft"
    published_at: str | None = None


class NewsCategoryIn(BaseModel):
    """栏目的新增/局部更新请求；未设置的字段不会出现在 dump 结果中。"""

    model_config = ConfigDict(extra="ignore")

    code: str | None = None
    name: str | None = None
    sort_order: Annotated[int | None, BlankNone] = None
    is_visible: Annotated[bool | None, BlankNone] = None


class NewsAssetIn(BaseModel):
    """图片上传请求：Base64 内容与声明 MIME。"""

    model_config = ConfigDict(extra="ignore")

    mime: str
    data_base64: str


class NewsStatusIn(BaseModel):
    """状态流转请求。"""

    model_config = ConfigDict(extra="ignore")

    status: str
