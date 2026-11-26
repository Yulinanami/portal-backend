"""文档库请求体模型。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class DocumentIn(BaseModel):
    """单篇文档新增/更新请求；`id`、`title`、`module`、`kind` 的不可变规则由 service 保证。"""

    model_config = ConfigDict(extra="ignore")

    id: str
    module: str
    title: str
    kind: str
    markdown: str
    refs: str = ""


class DocumentImportIn(BaseModel):
    """整库导入请求；单篇结构与数量上限由 service 校验。"""

    model_config = ConfigDict(extra="ignore")

    schema_version: int
    documents: list[dict[str, Any]]
    library_revision: int | None = None
    expected_library_revision: int | None = None
