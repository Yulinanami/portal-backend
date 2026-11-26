"""中心概况请求体模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class AboutIn(BaseModel):
    """中心概况正文（Markdown）。"""

    model_config = ConfigDict(extra="ignore")

    intro_markdown: str = ""
    org_markdown: str = ""
