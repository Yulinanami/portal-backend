"""操作文档库与接入指南请求、查询与响应模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from portal.core.constants import DOCUMENT_MODULES

DOC_ID_PATTERN = r"^[a-z0-9-]{1,64}$"
MAX_DOCS = 100


class DocumentCreate(BaseModel):
    """单篇文档新增请求。"""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(pattern=DOC_ID_PATTERN, description="文档标识，小写字母、数字与连字符")
    module: str = Field(description="文档所属平台模块编码")
    title: str = Field(description="文档标题，1–120 字符")
    kind: Literal["操作指南", "接入文档"] = Field(description="文档类型")
    markdown: str = Field(description="Markdown 正文，不能为空且不超过 150000 字符")
    refs: str = Field(default="", max_length=10_000, description="关联参考来源说明")

    @field_validator("module")
    @classmethod
    def _validate_module(cls, value: str) -> str:
        if value not in DOCUMENT_MODULES:
            raise ValueError("文档所属平台不正确。")
        return value

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not (0 < len(cleaned) <= 120):
            raise ValueError("文档标题为空或超过 120 字符。")
        return cleaned

    @field_validator("markdown")
    @classmethod
    def _validate_markdown(cls, value: str) -> str:
        if not (0 < len(value.strip()) <= 150_000):
            raise ValueError("文档正文为空或超过 150000 字符。")
        return value


class DocumentUpdate(DocumentCreate):
    """单篇文档更新请求（已有文档的 title/module/kind 由 service 保持不可变）。"""


class DocumentImportRequest(BaseModel):
    """文档整库导入请求。"""

    model_config = ConfigDict(extra="ignore")

    schema_version: Literal[1] = Field(description="导入格式版本号，固定为 1")
    documents: list[DocumentCreate] = Field(max_length=MAX_DOCS, description="待导入文档列表")
    library_revision: int | None = Field(default=None, description="文档库修订号（兼容字段）")
    expected_library_revision: int | None = Field(
        default=None, description="期望的文档库修订号（用于乐观锁校验）"
    )

    @field_validator("documents")
    @classmethod
    def _validate_documents(cls, items: list[DocumentCreate]) -> list[DocumentCreate]:
        seen: set[str] = set()
        for item in items:
            if item.id == "model-api" and item.module != "model":
                raise ValueError("模型接入文档必须属于模型服务。")
            if item.id in seen:
                raise ValueError("导入的文档 ID 重复。")
            seen.add(item.id)
        return items


class DocumentListQuery(BaseModel):
    """文档分页查询参数。"""

    q: str = Field(default="", description="标题或正文关键词搜索")
    module: str = Field(default="", description="平台模块筛选")
    kind: str = Field(default="", description="文档类型筛选：操作指南 / 接入文档")
    page: int = Field(default=1, description="页码")
    page_size: int = Field(default=20, description="每页条数")


class DocumentResponse(BaseModel):
    """单篇文档标准视图。"""

    id: str = Field(description="文档标识")
    module: str = Field(description="所属平台模块编码")
    title: str = Field(description="文档标题")
    kind: Literal["操作指南", "接入文档"] = Field(description="文档类型")
    markdown: str = Field(description="Markdown 正文")
    refs: str = Field(description="参考来源说明")
    updated: str = Field(description="最近更新日期（北京时间）")
    row_version: int = Field(description="单篇文档乐观锁版本号")


class DocumentSaveResponse(DocumentResponse):
    """单篇文档新增或更新响应。"""

    library_revision: int = Field(description="文档库最新全局修订号")


class DocumentListResponse(BaseModel):
    """文档分页列表响应。"""

    items: list[DocumentResponse] = Field(description="当前页文档列表")
    documents: list[DocumentResponse] = Field(description="当前页文档列表（兼容别名）")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页条数")
    total: int = Field(description="匹配文档总数")
    schema_version: int = Field(description="文档库结构版本号")
    library_revision: int = Field(description="文档库全局修订号")


class DocumentImportResponse(BaseModel):
    """文档整库导入响应。"""

    documents: list[DocumentResponse] = Field(description="导入后的全量文档列表")
    library_revision: int = Field(description="文档库最新全局修订号")


class DocumentExportResponse(BaseModel):
    """文档整库导出 JSON 响应。"""

    schema_version: int = Field(description="导出格式版本号")
    documents: list[DocumentResponse] = Field(description="全量文档列表")
    library_revision: int = Field(description="文档库当前全局修订号")
