"""人员管理请求体模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class PersonIn(BaseModel):
    """人员新增/编辑请求；角色与状态标签的中文取值由 service 校验。"""

    model_config = ConfigDict(extra="ignore")

    code: str
    name: str
    email: str = ""
    department: str = ""
    group: str = ""
    role: str
    status: str
