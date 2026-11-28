"""个人中心请求体模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ReadAllIn(BaseModel):
    """批量已读请求：不传 `notification_ids` 表示按当前用户全部未读置已读。"""

    model_config = ConfigDict(extra="ignore")

    notification_ids: list[str] | None = Field(default=None, max_length=1000)

    @field_validator("notification_ids")
    @classmethod
    def _validate_notification_ids(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and not all(item.isdecimal() for item in value):
            raise ValueError("消息 ID 格式不正确。")
        return value
