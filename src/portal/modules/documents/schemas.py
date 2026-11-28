"""文档库请求体模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from portal.core.constants import DOCUMENT_MODULES

DOC_ID_PATTERN = r"^[a-z0-9-]{1,64}$"
MAX_DOCS = 100


class DocumentIn(BaseModel):
    """单篇文档新增/更新请求；已存在文档的不可变元信息由 service 保留。"""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(pattern=DOC_ID_PATTERN)
    module: str
    title: str
    kind: Literal["操作指南", "接入文档"]
    markdown: str
    refs: str = Field(default="", max_length=10_000)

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


class DocumentImportIn(BaseModel):
    """整库导入请求。"""

    model_config = ConfigDict(extra="ignore")

    schema_version: Literal[1]
    documents: list[DocumentIn] = Field(max_length=MAX_DOCS)
    library_revision: int | None = None
    expected_library_revision: int | None = None

    @field_validator("documents")
    @classmethod
    def _validate_documents(cls, items: list[DocumentIn]) -> list[DocumentIn]:
        seen: set[str] = set()
        for item in items:
            if item.id == "model-api" and item.module != "model":
                raise ValueError("模型接入文档必须属于模型服务。")
            if item.id in seen:
                raise ValueError("导入的文档 ID 重复。")
            seen.add(item.id)
        return items
