"""个人中心、消息通知与操作日志请求、查询与响应模型。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from portal.schemas.common import BlankFalse, DaysWindow, PaginationQuery, TaskRecordResponse

NotificationIdStr = Annotated[str, Field(pattern=r"^[0-9]+$")]


class MessageReadAllRequest(BaseModel):
    """批量已读请求：不传 `notification_ids` 表示按当前用户全部未读置已读。"""

    notification_ids: list[NotificationIdStr] | None = Field(
        default=None,
        max_length=1000,
        description="需要置为已读的消息 ID 列表；不传或空列表时全部置已读",
    )


class PersonalRecordsQuery(PaginationQuery):
    """个人办理记录分页查询参数。"""

    scope: Annotated[str, AfterValidator(str.strip)] = Field(
        default="", description="查询范围：self / platform"
    )


class PersonalHomeQuery(BaseModel):
    """个人首页聚合查询参数。"""

    scope: Annotated[str, AfterValidator(str.strip)] = Field(
        default="", description="查询范围：self / platform"
    )


class PersonalOverviewQuery(BaseModel):
    """个人总览跨平台聚合查询参数。"""

    model_config = ConfigDict(populate_by_name=True)

    days: DaysWindow = Field(default=DaysWindow.THIRTY, description="统计天数，仅支持 7 或 30")
    from_date: str = Field(default="", alias="from", description="起始日期（YYYY-MM-DD）")
    to: str = Field(default="", description="结束日期（YYYY-MM-DD）")
    model_id: str = Field(default="", description="按模型 ID 筛选")
    model: str = Field(default="", description="按模型名称筛选")


class MessagesQuery(PaginationQuery):
    """站内消息分页筛选查询参数。"""

    kind: str = Field(default="", description="消息类型筛选")
    read: Literal["", "全部", "true", "false", "read", "unread", "已读", "未读"] = Field(
        default="", description="已读状态筛选：全部 / read / unread / 已读 / 未读"
    )


class OperationLogsQuery(PaginationQuery):
    """操作日志与审计日志查询参数。"""

    scope: Annotated[str, AfterValidator(str.strip)] = Field(
        default="", description="范围：audit 表示管理员查看全站审计日志"
    )
    audit: Annotated[bool, BlankFalse] = Field(
        default=False, description="传 1 或 true 时查看全站审计日志"
    )
    action: Annotated[str, AfterValidator(str.strip)] = Field(
        default="", description="按动作标识精确筛选"
    )
    result: Annotated[str, AfterValidator(str.strip)] = Field(
        default="", description="按结果筛选：success / failed / denied"
    )
    q: Annotated[str, AfterValidator(str.strip)] = Field(
        default="", description="操作人、动作或对象关键词"
    )
    page_size: int = Field(default=100, ge=1, le=200, description="每页条数（1–200）")


class PersonalRecordsSummaryResponse(BaseModel):
    """个人办理记录汇总指标。"""

    records: int = Field(description="记录总条数")
    results: int = Field(description="已有结果产物的记录条数")


class PersonalRecordsResponse(BaseModel):
    """个人办理记录分页响应。"""

    items: list[TaskRecordResponse] = Field(description="当前页任务记录")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页条数")
    total: int = Field(description="总条数")
    summary: PersonalRecordsSummaryResponse = Field(description="全量记录汇总")
    state: str = Field(
        description="数据状态：ready / partial / not_connected / missing_employee_no"
    )
    scope: str = Field(description="实际生效范围：self / platform")
    truncated: bool = Field(description="上游分页是否触发上限截断")
    message: str = Field(description="状态或降级提示文案")


class MessageResponse(BaseModel):
    """站内通知消息条目。"""

    id: str = Field(description="消息 ID")
    kind: str = Field(description="消息类型标签")
    title: str = Field(description="消息标题")
    description: str = Field(description="消息正文描述")
    platform: str = Field(description="来源平台：assistant / data")
    object: str = Field(description="关联业务对象引用")
    time: str = Field(description="发生时间（北京时间）")
    read: bool = Field(description="是否已读")
    state: str = Field(description="关联业务状态")
    owner: str = Field(description="接收人用户 ID")
    url: str = Field(description="详情跳转链接")


class PersonalHomeSummaryResponse(PersonalRecordsSummaryResponse):
    """个人首页聚合汇总指标。"""

    unread: int = Field(description="未读消息数量")


class PersonalHomeResponse(BaseModel):
    """个人首页全量聚合响应。"""

    records: list[TaskRecordResponse] = Field(description="办理记录列表")
    messages: list[MessageResponse] = Field(description="站内消息列表")
    summary: PersonalHomeSummaryResponse = Field(description="记录与未读消息汇总")
    state: str = Field(description="办理记录集成状态")


class PersonalResearchSummaryResponse(BaseModel):
    """个人总览中的科研记录汇总。"""

    records: int = Field(description="科研任务条数")
    results: int | None = Field(default=None, description="已有产物的记录条数")


class PersonalResearchOverviewResponse(BaseModel):
    """个人总览中的科研助手概览区块。"""

    state: str = Field(description="区块状态")
    scope: str = Field(description="生效范围：self / platform")
    records: list[TaskRecordResponse] = Field(description="科研任务记录列表")
    summary: PersonalResearchSummaryResponse = Field(description="科研记录汇总")
    coverage: str = Field(description="统计覆盖范围说明")
    truncated: bool | None = Field(default=None, description="科研任务分页是否截断")


class PersonalOverviewServiceBlockResponse(BaseModel):
    """个人总览中模型服务与智能体平台的聚合区块。"""

    model_config = ConfigDict(extra="allow")

    state: str = Field(description="区块状态：ready / partial / forbidden / failed / not_connected")
    scope: str = Field(description="数据作用域")
    message: str = Field(default="", description="提示或降级说明")


class PersonalOverviewResponse(BaseModel):
    """个人总览页跨平台聚合响应。"""

    newapi: PersonalOverviewServiceBlockResponse = Field(description="模型服务概览区块")
    research: PersonalResearchOverviewResponse = Field(description="科研助手概览区块")
    dify: PersonalOverviewServiceBlockResponse = Field(description="智能体平台概览区块")
    records: list[TaskRecordResponse] = Field(description="科研任务记录列表")
    actual_scope: str = Field(description="实际生效的数据范围：self / platform")


class MessageListResponse(BaseModel):
    """站内消息分页列表响应。"""

    items: list[MessageResponse] = Field(description="当前页消息列表")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页条数")
    total: int = Field(description="筛选后消息总数")
    unread: int = Field(description="当前用户全部未读消息数")


class MessageItemsResponse(BaseModel):
    """标记消息已读后的全量消息列表响应。"""

    items: list[MessageResponse] = Field(description="当前用户最新消息列表")


class OperationLogResponse(BaseModel):
    """操作日志与审计日志条目。"""

    id: str = Field(description="日志 ID")
    time: str = Field(description="记录时间（北京时间）")
    name: str = Field(description="操作人姓名")
    actor: str = Field(description="操作人姓名（兼容字段）")
    user: str = Field(description="操作人姓名（兼容字段）")
    action: str = Field(description="操作动作标识")
    object: str | None = Field(default=None, description="操作对象 ID")
    object_type: str | None = Field(default=None, description="操作对象类型")
    result: str = Field(description="执行结果：success / failed / denied")
    detail: Any = Field(default=None, description="附加明细 JSON")
    ip: str = Field(description="客户端 IP")
    request_id: str = Field(description="请求追踪 ID")
    owner: str = Field(description="当前登录用户 ID")


class OperationLogListResponse(BaseModel):
    """操作日志与审计日志分页响应。"""

    items: list[OperationLogResponse] = Field(description="当前页日志列表")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页条数")
    total: int = Field(description="匹配日志总数")
