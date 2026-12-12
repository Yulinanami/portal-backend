"""人员、角色管理请求、查询与响应模型。"""

from __future__ import annotations

from typing import Literal

from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from portal.schemas.auth import PersonResponse


def _clean_email(value: str | None) -> str:
    text = str(value or "").strip()
    if text.casefold() in {"", "null", "none", "nil", "undefined", "nan", "-"}:
        return ""
    return text


class PersonCreate(BaseModel):
    """创建或更新人员请求；超级管理员禁分配拦截（403）由 service 负责。"""

    model_config = ConfigDict(extra="ignore")

    code: str = Field(description="工号，1–64 字符")
    name: str = Field(description="姓名，1–120 字符")
    email: str = Field(default="", description="邮箱地址（可选）")
    department: str = Field(default="", description="部门名称")
    group: str = Field(default="", description="课题组名称（填写时须同时填写部门）")
    role: Literal["超级管理员", "系统管理员", "科研人员"] = Field(description="门户角色显示名")
    status: Literal["启用", "停用"] = Field(description="账号状态")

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
        cleaned = _clean_email(cleaned)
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
    def _validate_group_requires_department(self) -> PersonCreate:
        if not self.department and self.group:
            raise ValueError("填写课题组时必须填写部门。")
        return self


class PersonUpdate(PersonCreate):
    """编辑人员请求体。"""


class PeopleQuery(BaseModel):
    """人员分页筛选查询参数。"""

    q: str = Field(default="", description="姓名、工号或邮箱关键词")
    department: str = Field(default="", description="部门名称筛选")
    group: str = Field(default="", description="课题组名称筛选")
    role: str = Field(default="", description="角色名称筛选")
    status: str = Field(default="", description="账号状态筛选：启用 / 停用")
    page: int = Field(default=1, description="页码")
    page_size: int = Field(default=20, description="每页条数")


class PeopleListResponse(BaseModel):
    """管理员人员分页列表响应。"""

    items: list[PersonResponse] = Field(description="当前页人员列表")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页条数")
    total: int = Field(description="匹配人员总数")


class RoleStatResponse(BaseModel):
    """角色权限与人数统计项。"""

    code: str = Field(description="角色编码")
    name: str = Field(description="角色显示名称")
    access_class: str = Field(description="访问级别：admin / user")
    count: int = Field(description="启用状态人员数量")
    description: str = Field(description="角色职责说明")


class RoleListResponse(BaseModel):
    """管理员角色统计响应。"""

    items: list[RoleStatResponse] = Field(description="角色统计列表")
    demo_accounts: int = Field(description="演示账号数量（恒为 0）")
