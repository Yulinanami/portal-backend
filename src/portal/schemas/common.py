"""通用响应封套、公开上下文、删除回执与外部平台共用模型。"""

from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

DataT = TypeVar("DataT")


class ApiMeta(BaseModel):
    """统一响应元信息；允许集成接口附加 `sources`、`missing_fields`、`as_of` 等字段。"""

    model_config = ConfigDict(extra="allow")

    state: str = Field(default="ready", description="响应状态标识")
    data_origin: str = Field(default="portal", description="数据来源：portal / api / seed")
    scope: str = Field(
        default="self", description="数据作用域：self / public / authorized / platform"
    )
    storage: str | None = Field(default=None, description="存储介质说明")
    sources: list[str] | None = Field(default=None, description="上游数据源列表")
    missing_fields: list[str] | None = Field(default=None, description="降级或截断的缺失字段")
    as_of: str | None = Field(default=None, description="上游数据截止时间")


class ApiResponse(BaseModel, Generic[DataT]):
    """全站统一成功响应封套，交由 FastAPI `response_model` 真实校验与序列化。"""

    code: str = Field(default="OK", description="业务状态码")
    message: str = Field(default="", description="提示信息")
    request_id: str = Field(description="请求追踪 ID")
    data: DataT = Field(description="业务响应数据")
    meta: ApiMeta = Field(description="响应元信息")


class PublicContextResponse(BaseModel):
    """公开页面当前会话的编辑权限上下文。"""

    signed_in: bool = Field(description="是否已登录门户")
    can_edit: bool = Field(description="是否具有管理员编辑权限")
    csrf_token: str = Field(description="管理员写请求所需的 CSRF 令牌，非管理员为空字符串")


class DeleteResponse(BaseModel):
    """通用删除操作响应。"""

    id: int = Field(description="已删除记录 ID")
    deleted: bool = Field(description="是否删除成功")


class UpstreamSection(BaseModel):
    """外部平台异步分块采集结果。"""

    model_config = ConfigDict(extra="allow")

    state: str = Field(description="区块状态：ready / empty / failed / not_connected")
    data: Any = Field(default=None, description="区块数据载体")
    message: str | None = Field(default=None, description="状态或错误说明")
    status: int | None = Field(default=None, description="上游失败时的 HTTP 状态码")
    ppuType: str | None = Field(default=None, description="算力加速卡型号标识")
    missing_fields: list[str] | None = Field(default=None, description="缺失字段列表")


class TaskRecordResponse(BaseModel):
    """科研助手与数据加工统一任务记录视图。"""

    id: str = Field(description="任务 ID")
    name: str = Field(description="任务名称")
    platform: str = Field(description="来源平台：assistant / data")
    kind: str = Field(description="任务类型中文标签")
    state: str = Field(description="任务状态")
    updated: str = Field(description="更新时间（北京时间）")
    result: bool = Field(description="是否已有产物")
    units: int = Field(description="处理条目数")
    owner: str = Field(description="归属用户 ID")
    url: str | None = Field(default=None, description="上游任务详情链接")
