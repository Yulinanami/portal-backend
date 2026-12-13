"""人员、角色管理请求、查询与响应模型。"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    model_validator,
)

from portal.core.security import clean_email
from portal.schemas.auth import PersonResponse
from portal.schemas.common import PaginationQuery


class PersonCreate(BaseModel):
    """创建或更新人员请求；超级管理员禁分配拦截（403）由 service 负责。"""

    model_config = ConfigDict(str_strip_whitespace=True)

    code: str = Field(min_length=1, max_length=64, description="工号，1–64 字符")
    name: str = Field(min_length=1, max_length=120, description="姓名，1–120 字符")
    email: Annotated[EmailStr | Literal[""], BeforeValidator(clean_email)] = Field(
        default="", description="邮箱地址（可选）"
    )
    department: str = Field(default="", max_length=120, description="部门名称")
    group: str = Field(
        default="", max_length=120, description="课题组名称（填写时须同时填写部门）"
    )
    role: Literal["超级管理员", "系统管理员", "科研人员"] = Field(description="门户角色显示名")
    status: Literal["启用", "停用"] = Field(description="账号状态")

    @model_validator(mode="after")
    def _validate_group_requires_department(self) -> PersonCreate:
        if not self.department and self.group:
            raise ValueError("填写课题组时必须填写部门。")
        return self


class PersonUpdate(PersonCreate):
    """编辑人员请求体。"""


class PeopleQuery(PaginationQuery):
    """人员分页筛选查询参数。"""

    q: Annotated[str, AfterValidator(str.strip)] = Field(
        default="", description="姓名、工号或邮箱关键词"
    )
    department: str = Field(default="", description="部门名称筛选")
    group: str = Field(default="", description="课题组名称筛选")
    role: str = Field(default="", description="角色名称筛选")
    status: str = Field(default="", description="账号状态筛选：启用 / 停用")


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
