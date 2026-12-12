"""模型服务（NewAPI）请求、查询与响应模型。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from portal.schemas.common import UpstreamSection


class ModelCredentialBind(BaseModel):
    """个人访问令牌绑定请求；128 长度上限由 service 校验。"""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    token: str = Field(min_length=1, description="NewAPI 个人访问令牌")


class ModelKeyCreate(BaseModel):
    """新建密钥请求；名称的 50 字节上限由 service 校验。"""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=1, description="密钥名称，不超过 50 字节")


class ModelOverviewQuery(BaseModel):
    """模型用量概览查询参数。"""

    model_config = ConfigDict(populate_by_name=True)

    days: int = Field(default=30, description="统计天数，仅支持 7 或 30")
    from_date: str = Field(default="", alias="from", description="起始日期（YYYY-MM-DD）")
    to: str = Field(default="", description="结束日期（YYYY-MM-DD）")
    model_id: str = Field(default="", description="按模型 ID 筛选")
    model: str = Field(default="", description="按模型名称筛选")


class ModelCatalogQuery(BaseModel):
    """模型目录查询参数。"""

    catalog_scope: str = Field(default="pricing", description="目录范围：pricing / available")
    q: str = Field(default="", description="模型名称或描述关键词")
    page: int = Field(default=1, description="页码")
    page_size: int = Field(default=20, description="每页条数")


class ModelLogsQuery(BaseModel):
    """模型调用日志查询参数。"""

    model_config = ConfigDict(populate_by_name=True)

    from_date: str = Field(default="", alias="from", description="起始日期（YYYY-MM-DD）")
    to: str = Field(default="", description="结束日期（YYYY-MM-DD）")
    model_id: str = Field(default="", description="按模型 ID 筛选")
    model: str = Field(default="", description="按模型名称筛选")
    status: str = Field(default="all", description="调用结果筛选：all / 成功 / 失败")
    page: int = Field(default=1, description="页码")
    page_size: int = Field(default=20, description="每页条数")


class ModelKeysQuery(BaseModel):
    """个人 API 密钥分页查询参数。"""

    page: int = Field(default=1, description="页码")
    page_size: int = Field(default=20, description="每页条数")


class ModelDashboardQuery(BaseModel):
    """模型驾驶舱查询参数。"""

    days: int = Field(default=30, description="统计天数，仅支持 7 或 30")
    site: str = Field(default="", description="传 1 或 true 时仅读取站点状态")
    overview: str = Field(default="", description="传 platform 时管理员读取全站汇总概览")
    calls: str = Field(default="", description="传 1 或 true 时补充各模型窗口调用次数")


class ModelCredentialResponse(BaseModel):
    """模型平台个人令牌绑定状态响应。"""

    configured: bool = Field(description="是否已绑定当前平台地址的个人令牌")
    user_id: str | int | None = Field(default=None, description="NewAPI 外部用户 ID")
    username: str | None = Field(default=None, description="绑定时校验通过的 NewAPI 用户名")
    platform_base: str = Field(description="当前生效的 NewAPI 平台基址")


class ModelPeriodResponse(BaseModel):
    """模型用量统计起止日期窗口。"""

    model_config = ConfigDict(populate_by_name=True)

    from_date: str = Field(alias="from", description="起始日期（YYYY-MM-DD）")
    to: str = Field(description="结束日期（YYYY-MM-DD）")


class ModelAccountSummaryResponse(BaseModel):
    """NewAPI 账户额度与请求摘要。"""

    id: Any = Field(default=None, description="NewAPI 用户 ID")
    username: str | None = Field(default=None, description="NewAPI 用户名")
    group: str | None = Field(default=None, description="所在分组")
    quota: int | float | None = Field(default=None, description="剩余额度")
    used_quota: int | float | None = Field(default=None, description="已用额度")
    request_count: int | None = Field(default=None, description="请求次数")
    quota_unit: str | None = Field(default=None, description="额度单位说明")


class ModelOverviewFrontendResponse(BaseModel):
    """模型概览前端兼容块。"""

    model_live: dict[str, Any] = Field(description="前端实时模型视图数据")


class ModelOverviewResponse(BaseModel):
    """个人/全站模型用量概览响应。"""

    summary: ModelAccountSummaryResponse = Field(description="账户额度与调用汇总")
    period: ModelPeriodResponse = Field(description="统计日期窗口")
    sections: dict[str, UpstreamSection] = Field(description="统计与日汇总区块")
    account_state: str = Field(description="账号匹配状态：ready / failed / not_found")
    platform_base: str = Field(description="NewAPI 平台基址")
    message: str | None = Field(default=None, description="降级或错误说明")
    frontend: ModelOverviewFrontendResponse | None = Field(
        default=None, description="前端兼容视图数据"
    )


class ModelGroupRatioResponse(BaseModel):
    """模型分组倍率定义。"""

    name: str = Field(description="分组名称")
    ratio: int | float = Field(description="计费倍率")


class ModelPricingDetailResponse(BaseModel):
    """模型原始计费参数。"""

    quota_type: Any = Field(default=None, description="计费类型")
    model_ratio: Any = Field(default=None, description="输入倍率")
    completion_ratio: Any = Field(default=None, description="输出倍率")
    model_price: Any = Field(default=None, description="按次价格")
    billing_mode: Any = Field(default=None, description="计费模式")


class ModelCatalogItemResponse(BaseModel):
    """模型目录单项。"""

    id: str = Field(description="模型标识")
    name: str = Field(description="模型名称")
    description: str = Field(description="模型描述")
    vendor: Any = Field(description="所属厂商")
    tags: list[str] = Field(description="标签列表")
    groups: list[Any] = Field(description="可用分组列表")
    state: str = Field(description="目录可见状态")
    available: bool | None = Field(default=None, description="当前用户是否可用")
    price_mode: str = Field(description="计价模式：per_call / per_token")
    per_call_usd: Any = Field(default=None, description="按次调用美元单价")
    input_usd_per_million: float | None = Field(default=None, description="输入百万 Token 美元单价")
    output_usd_per_million: float | None = Field(
        default=None, description="输出百万 Token 美元单价"
    )
    input_fen_per_million: float | None = Field(default=None, description="保留字段")
    output_fen_per_million: float | None = Field(default=None, description="保留字段")
    ttft_ms: float | None = Field(default=None, description="首字延迟（保留字段）")
    pricing: ModelPricingDetailResponse = Field(description="原始计费明细")


class ModelCatalogResponse(BaseModel):
    """模型价格与可用目录分页响应。"""

    items: list[ModelCatalogItemResponse] = Field(description="当前页模型列表")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页条数")
    total: int = Field(description="匹配模型总数")
    groups: list[ModelGroupRatioResponse] = Field(description="分组倍率列表")
    message: str | None = Field(default=None, description="个人令牌回退提示")


class ModelLogItemResponse(BaseModel):
    """模型调用日志单项。"""

    id: str = Field(description="日志 ID")
    owner: str = Field(description="归属门户用户 ID")
    model: str = Field(description="调用模型名称")
    time: str = Field(description="调用时间（北京时间）")
    status: str = Field(description="调用状态：成功 / 失败 / 其他")
    type: int | None = Field(default=None, description="上游日志类型编码")
    use_time_ms: float | None = Field(default=None, description="耗时（毫秒）")
    input_tokens: int | None = Field(default=None, description="输入 Token 数")
    output_tokens: int | None = Field(default=None, description="输出 Token 数")
    token_name: str = Field(description="使用的密钥名称")
    code: Any = Field(default=None, description="保留字段")
    http_status: Any = Field(default=None, description="保留字段")


class ModelLogListResponse(BaseModel):
    """模型调用日志分页响应。"""

    items: list[ModelLogItemResponse] = Field(description="当前页日志列表")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页条数")
    total: int | None = Field(default=None, description="总条数")


class ModelKeyItemResponse(BaseModel):
    """个人模型 API 密钥列表项。"""

    id: str = Field(description="密钥 ID")
    owner: str = Field(description="归属门户用户 ID")
    name: str = Field(description="密钥名称")
    status: Any = Field(default=None, description="密钥状态")
    remain_quota: Any = Field(default=None, description="剩余额度")
    used_quota: Any = Field(default=None, description="已用额度")
    unlimited_quota: Any = Field(default=None, description="是否不限额度")
    expired_time: Any = Field(default=None, description="过期时间戳")
    created_time: Any = Field(default=None, description="创建时间戳")
    accessed_time: Any = Field(default=None, description="最近使用时间戳")
    masked: str = Field(description="脱敏后的密钥掩码")


class ModelKeyListResponse(BaseModel):
    """个人模型 API 密钥列表响应。"""

    items: list[ModelKeyItemResponse] = Field(description="密钥列表")
    total: int | None = Field(default=None, description="总条数")
    page: int | None = Field(default=None, description="当前页码")
    page_size: int | None = Field(default=None, description="每页条数")
    state: str | None = Field(default=None, description="未连接时状态标记")
    message: str | None = Field(default=None, description="提示信息")


class ModelKeyCreateResponse(BaseModel):
    """新建密钥响应。"""

    name: str = Field(description="新建密钥名称")


class ModelKeyRevealResponse(BaseModel):
    """揭示密钥明文响应。"""

    key: str = Field(description="完整 API 密钥字符串")


class ModelTrendPointResponse(BaseModel):
    """模型平台按日用量趋势点。"""

    date: str = Field(description="日期（YYYY-MM-DD）")
    calls: int = Field(description="调用次数")
    tokens: int = Field(description="Token 消耗量")
    quota: int = Field(description="消耗额度")


class ModelDashboardTokensResponse(BaseModel):
    """模型平台 Token 汇总统计。"""

    total: int = Field(description="总 Token 消耗")
    by_model: dict[str, int] = Field(description="按模型分布的 Token 消耗")


class ModelDashboardOverviewResponse(BaseModel):
    """管理员全站模型驾驶舱聚合视图。"""

    summary: dict[str, Any] = Field(description="服务质量与调用汇总")
    models: list[dict[str, Any]] = Field(description="各模型统计列表")
    trend: list[ModelTrendPointResponse] = Field(description="按日调用与 Token 趋势")
    days: int = Field(description="统计天数")
    tokens: ModelDashboardTokensResponse = Field(description="Token 汇总")
    live: dict[str, int | float] = Field(description="实时速率指标（rpm / tpm / quota）")


class ModelDashboardResponse(BaseModel):
    """模型服务驾驶舱响应。"""

    sections: dict[str, UpstreamSection] = Field(description="上游接口分块数据")
    overview: ModelDashboardOverviewResponse | None = Field(
        default=None, description="管理员全站概览（overview=platform 时返回）"
    )
    history: Any = Field(default=None, description="历史趋势兼容字段")
    token_history: Any = Field(default=None, description="Token 历史兼容字段")
    message: str | None = Field(default=None, description="状态说明")
    frontend: dict[str, Any] | None = Field(default=None, description="前端兼容视图数据")
