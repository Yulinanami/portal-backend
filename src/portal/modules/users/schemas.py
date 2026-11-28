"""人员管理请求体模型。"""

from __future__ import annotations

from typing import Literal

from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from portal.auth.service import clean_email


class PersonIn(BaseModel):
    """人员新增/编辑请求；超级管理员禁分配拦截（403）由 service 负责。"""

    model_config = ConfigDict(extra="ignore")

    code: str
    name: str
    email: str = ""
    department: str = ""
    group: str = ""
    role: Literal["超级管理员", "系统管理员", "科研人员"]
    status: Literal["启用", "停用"]

    @field_validator("code")
    @classmethod
    def _validate_code(cls, value: str) -> str:
        cleaned = value.strip()
        if not (1 <= len(cleaned) <= 64):
            raise ValueError("工号不能为空且不能超过 64 字符。")
        return cleaned

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not (1 <= len(cleaned) <= 120):
            raise ValueError("姓名不能为空且不能超过 120 字符。")
        return cleaned

    @field_validator("email")
    @classmethod
    def _validate_email_value(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) > 254:
            raise ValueError("邮箱长度不能超过 254 字符。")
        cleaned = clean_email(cleaned)
        if cleaned:
            try:
                validate_email(cleaned, check_deliverability=False)
            except EmailNotValidError as exc:
                raise ValueError("邮箱格式不正确。") from exc
        return cleaned

    @field_validator("department", "group")
    @classmethod
    def _validate_org_text(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) > 120:
            raise ValueError("部门或课题组名称不能超过 120 字符。")
        return cleaned

    @model_validator(mode="after")
    def _validate_group_requires_department(self) -> PersonIn:
        if not self.department and self.group:
            raise ValueError("填写课题组时必须填写部门。")
        return self
