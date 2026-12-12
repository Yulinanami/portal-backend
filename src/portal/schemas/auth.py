"""认证、会话与人员标准视图模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class WhoamiResponse(BaseModel):
    """兼容 `/api/whoami` 与前端启动身份摘要的用户视图。"""

    id: str = Field(description="用户 ID")
    name: str = Field(description="用户姓名")
    username: str = Field(description="工号")
    person_code: str = Field(description="人员编码/工号")
    unit: str = Field(description="所属部门名称")
    email: str = Field(description="邮箱地址")
    mobile: str = Field(description="手机号（保留字段）")
    roles: str = Field(description="角色编码")
    job_title_code: str = Field(description="职务编号字符串（逗号分隔）")
    job_title_codes: list[str] = Field(description="职务编号列表")
    job_title: str = Field(description="职务显示名称")
    job_titles: list[str] = Field(description="职务显示名称列表")


class PersonResponse(BaseModel):
    """门户人员标准序列化视图。"""

    id: str = Field(description="用户 ID")
    user_id: str = Field(description="用户 ID")
    code: str = Field(description="工号")
    name: str = Field(description="姓名")
    email: str = Field(description="邮箱地址")
    department: str = Field(description="部门名称")
    group: str = Field(description="课题组名称")
    role: str = Field(description="角色中文名称")
    role_code: str = Field(description="角色编码")
    job_title_code: str = Field(description="职务编号字符串")
    job_title_codes: list[str] = Field(description="职务编号列表")
    job_title: str = Field(description="职务显示名称")
    job_titles: list[str] = Field(description="职务显示名称列表")
    status: str = Field(description="账号状态：启用 / 停用")
    bound: bool = Field(description="是否已绑定外部认证身份")
    identity_state: str = Field(description="外部认证状态：current / stale / unbound")
    identity: str = Field(description="外部认证状态显示名")
    created: str = Field(description="创建时间（北京时间）")
    updated: str = Field(description="更新时间（北京时间）")
    last_login: str = Field(description="最近登录时间（北京时间）")
    row_version: int = Field(description="乐观锁版本号")


class SessionPersonResponse(PersonResponse):
    """会话中的人员视图（补充所属单位字段）。"""

    unit: str = Field(description="优先取课题组名，否则取部门名")


class SessionResponse(BaseModel):
    """当前登录会话上下文响应。"""

    person: SessionPersonResponse = Field(description="当前登录人员详情")
    csrf_token: str = Field(description="当前会话 CSRF 令牌")
    mode: Literal["authenticated"] = Field(description="会话模式")
    role_code: str = Field(description="当前用户角色编码")


class SsoPrepareResponse(BaseModel):
    """平台单点登录预检响应。"""

    authorization_url: str = Field(description="目标平台单点授权跳转地址")
