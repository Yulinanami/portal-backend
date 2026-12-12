"""新闻与通知模块请求、查询与响应模型。"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

# 前端表单会把未填写的数字/开关提交为空串，在模型边界统一归一。
BlankNone = BeforeValidator(lambda value: None if value == "" else value)
BlankFalse = BeforeValidator(lambda value: False if value == "" else value)
BlankZero = BeforeValidator(lambda value: 0 if value == "" else value)
BlankTrue = BeforeValidator(lambda value: True if value == "" else value)

MAX_BODY_CHARS = 100_000
MAX_TITLE = 120
MAX_SUMMARY = 300
CODE_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,23}$")
NewsStatus = Literal["draft", "published", "offline"]


class NewsArticleCreate(BaseModel):
    """创建新闻/通知文章请求。"""

    model_config = ConfigDict(extra="ignore")

    title: str = Field(description="文章标题，1–120 字")
    category_code: str = Field(description="所属栏目标识")
    body_markdown: str = Field(description="Markdown 正文，不能为空且不超过 100000 字符")
    summary: str = Field(default="", description="文章摘要，不超过 300 字；留空时自动从正文生成")
    cover_asset_id: Annotated[int | None, BlankNone] = Field(
        default=None, description="封面图片资产 ID"
    )
    pinned: Annotated[bool, BlankFalse] = Field(default=False, description="是否置顶")
    status: NewsStatus = Field(default="draft", description="文章状态：draft / published / offline")
    published_at: str | None = Field(default=None, description="北京时间发布时间")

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


class NewsArticleUpdate(NewsArticleCreate):
    """更新新闻/通知文章请求。"""


class NewsCategoryCreate(BaseModel):
    """新增新闻栏目请求（`code` 与 `name` 必填）。"""

    model_config = ConfigDict(extra="ignore")

    code: str = Field(description="栏目标识，小写字母开头，2–24 位小写字母、数字或连字符")
    name: str = Field(description="栏目名称，1–20 字")
    sort_order: Annotated[int, BlankZero] = Field(
        default=0, ge=0, le=999, description="排序值，0–999"
    )
    is_visible: Annotated[bool, BlankTrue] = Field(default=True, description="是否在前台显示")

    @field_validator("code")
    @classmethod
    def _validate_code(cls, value: str) -> str:
        cleaned = value.strip()
        if not CODE_PATTERN.match(cleaned):
            raise ValueError("栏目标识只能用小写字母、数字和连字符，2–24 位。")
        return cleaned

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not (1 <= len(cleaned) <= 20):
            raise ValueError("栏目名称需为 1–20 字。")
        return cleaned


class NewsCategoryUpdate(BaseModel):
    """编辑新闻栏目局部更新请求；未设置字段保持原值不变。"""

    model_config = ConfigDict(extra="ignore")

    code: str | None = Field(default=None, description="栏目标识（不可修改，如传须与原值一致）")
    name: str | None = Field(default=None, description="栏目名称，1–20 字")
    sort_order: Annotated[int | None, BlankNone] = Field(
        default=None, ge=0, le=999, description="排序值，0–999"
    )
    is_visible: Annotated[bool | None, BlankNone] = Field(
        default=None, description="是否在前台显示"
    )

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


class NewsAssetUpload(BaseModel):
    """上传新闻封面或正文插图请求。"""

    model_config = ConfigDict(extra="ignore")

    mime: str = Field(description="声明图片 MIME：image/png、image/jpeg、image/webp、image/gif")
    data_base64: str = Field(description="Base64 编码图片内容，可带 data URI 前缀")


class NewsStatusUpdate(BaseModel):
    """变更文章发布状态请求。"""

    model_config = ConfigDict(extra="ignore")

    status: NewsStatus = Field(description="目标状态：draft / published / offline")


class NewsPublicListQuery(BaseModel):
    """公开新闻列表查询参数。"""

    category: str = Field(default="", description="栏目标识，不传时查询全部可见栏目")
    page: int = Field(default=1, description="页码，自动钳制在 1–500")
    page_size: int = Field(default=10, description="每页条数，自动钳制在 1–50")


class AdminNewsListQuery(BaseModel):
    """后台新闻列表查询参数。"""

    status: str = Field(default="all", description="状态筛选：all / draft / published / offline")
    category: str = Field(default="", description="栏目标识筛选")
    q: str = Field(default="", description="标题或摘要关键词搜索")
    page: int = Field(default=1, description="页码，自动钳制在 1–500")
    page_size: int = Field(default=20, description="每页条数，自动钳制在 1–100")


class NewsCategoryResponse(BaseModel):
    """公开栏目列表项。"""

    id: int = Field(description="栏目 ID")
    code: str = Field(description="栏目标识")
    name: str = Field(description="栏目名称")
    sort_order: int = Field(description="排序值")
    is_visible: int = Field(description="是否可见：1 可见，0 隐藏")
    count: int = Field(description="文章数量统计")


class NewsCategoryListResponse(BaseModel):
    """公开栏目列表响应。"""

    items: list[NewsCategoryResponse] = Field(description="栏目列表")


class NewsPublicItemResponse(BaseModel):
    """公开新闻列表项基础结构。"""

    id: int = Field(description="文章 ID")
    title: str = Field(description="文章标题")
    summary: str = Field(description="文章摘要")
    category_code: str = Field(description="所属栏目标识")
    category_name: str = Field(description="所属栏目名称")
    pinned: int = Field(description="是否置顶：1 置顶，0 普通")
    published_at: str = Field(description="北京时间发布时间展示文本")
    cover: str = Field(description="封面图片地址，无封面时为空字符串")
    author: str = Field(description="作者显示名称")


class NewsListResponse(BaseModel):
    """公开新闻分页列表响应。"""

    category: str = Field(description="筛选的栏目标识，未筛选时为空字符串")
    category_name: str = Field(description="筛选的栏目名称")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页条数")
    total: int = Field(description="总条数")
    items: list[NewsPublicItemResponse] = Field(description="文章列表")


class NewsPublicDetailResponse(NewsPublicItemResponse):
    """公开新闻详情响应。"""

    body_markdown: str = Field(description="Markdown 正文")
    updated_at: str = Field(description="北京时间更新时间展示文本")


class NewsArchivedRedirectResponse(BaseModel):
    """曾发布文章已归档时的跳转提示响应。"""

    redirect: str = Field(description="前端跳转目标路径")
    reason: Literal["archived"] = Field(description="跳转原因标识")


class AdminNewsItemResponse(NewsPublicItemResponse):
    """管理端新闻列表项。"""

    status: NewsStatus = Field(description="文章状态：draft / published / offline")
    status_name: str = Field(description="状态中文名称")
    updated_at: str = Field(description="北京时间更新时间展示文本")
    row_version: int = Field(description="乐观锁版本号")
    cover_asset_id: int | None = Field(default=None, description="封面图片资产 ID")


class AdminNewsListResponse(BaseModel):
    """管理端新闻分页列表响应。"""

    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页条数")
    total: int = Field(description="总条数")
    items: list[AdminNewsItemResponse] = Field(description="文章列表")


class AdminNewsCategoryResponse(NewsCategoryResponse):
    """管理端新闻栏目列表项。"""

    row_version: int = Field(description="乐观锁版本号")


class AdminNewsCategoryListResponse(BaseModel):
    """管理端新闻栏目列表响应。"""

    items: list[AdminNewsCategoryResponse] = Field(description="栏目列表（含隐藏栏目）")


class AdminNewsDetailResponse(AdminNewsItemResponse):
    """管理端新闻详情及保存响应。"""

    body_markdown: str = Field(description="Markdown 正文")


class NewsStatusResponse(BaseModel):
    """变更文章状态响应。"""

    id: int = Field(description="文章 ID")
    status: NewsStatus = Field(description="变更后的状态")
    published_at: str = Field(description="北京时间发布时间展示文本")
    row_version: int = Field(description="最新乐观锁版本号")


class NewsCategoryMutationResponse(BaseModel):
    """新增或更新栏目响应。"""

    id: int = Field(description="栏目 ID")
    code: str = Field(description="栏目标识")
    name: str = Field(description="栏目名称")
    sort_order: int = Field(description="排序值")
    is_visible: int = Field(description="是否可见：1 可见，0 隐藏")
    row_version: int = Field(description="最新乐观锁版本号")


class NewsAssetUploadResponse(BaseModel):
    """上传新闻图片资产响应。"""

    id: int = Field(description="图片资产 ID")
    url: str = Field(description="图片访问路径")
    mime: str = Field(description="图片 MIME 类型")
    bytes: int = Field(description="图片字节大小")
    deduped: bool = Field(description="是否命中内容去重复用已有记录")
