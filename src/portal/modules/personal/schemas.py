"""个人中心请求体模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ReadAllIn(BaseModel):
    """批量已读请求：不传 `notification_ids` 表示按当前用户全部未读置已读。"""

    model_config = ConfigDict(extra="ignore")

    notification_ids: list[str] | None = None
