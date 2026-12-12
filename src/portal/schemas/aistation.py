"""AIStation 算力服务与驾驶舱查询及响应模型。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from portal.schemas.common import DaysWindow, PaginationQuery, UpstreamSection


class ComputeResourcesQuery(BaseModel):
    """管理员算力资源总览查询参数。"""

    days: DaysWindow = Field(default=DaysWindow.SEVEN, description="统计天数，仅支持 7 或 30")
    gpu_model: str = Field(default="all", description="按加速卡型号筛选")


class ComputeRankingsQuery(BaseModel):
    """管理员算力用时排行查询参数。"""

    days: DaysWindow = Field(default=DaysWindow.SEVEN, description="统计天数，仅支持 7 或 30")
    scope: Literal["department", "group"] = Field(
        default="department", description="排行视角：department / group"
    )


class ComputeListQuery(PaginationQuery):
    """算力任务或推理服务列表查询参数。"""

    q: str = Field(default="", description="名称关键词筛选")
    status: str = Field(default="", description="状态筛选")
    kind: str = Field(default="", description="任务类型筛选：training / development / workflow")


class ComputeImagesQuery(PaginationQuery):
    """算力镜像列表查询参数。"""

    q: str = Field(default="", description="镜像名称或描述关键词")


class ComputeJobDetailQuery(BaseModel):
    """算力任务详情查询参数。"""

    kind: str = Field(default="", description="任务类型校验参数")


class PersonalComputeQuery(BaseModel):
    """个人中心 AIStation 用量与近期任务查询参数。"""

    model_config = ConfigDict(populate_by_name=True)

    days: DaysWindow = Field(
        default=DaysWindow.THIRTY, description="统计天数，仅支持 7 或 30（自定义区间除外）"
    )
    from_date: str = Field(default="", alias="from", description="自定义开始日期（YYYY-MM-DD）")
    to: str = Field(default="", description="自定义结束日期（YYYY-MM-DD）")
    limit: int = Field(default=20, ge=1, le=20, description="返回近期任务条数上限（1–20）")


class ComputeJobCountsResponse(BaseModel):
    """各类算力任务与推理服务数量统计。"""

    training: int | None = Field(default=None, description="训练作业数量")
    development: int | None = Field(default=None, description="开发实例数量")
    workflow: int | None = Field(default=None, description="工作流数量")
    inference: int | None = Field(default=None, description="推理服务数量")


class ComputeJobStatsResponse(BaseModel):
    """训练作业实时资源占用统计。"""

    running: int | None = Field(default=None, description="运行中任务数")
    pending: int | None = Field(default=None, description="排队中任务数")
    unTerminatedNum: int | None = Field(default=None, description="未结束任务总数")
    acceleratorCardNum: int | None = Field(default=None, description="占用加速卡数")
    cpuNum: int | None = Field(default=None, description="占用 CPU 核数")


class ComputeRankingItemResponse(BaseModel):
    """算力用量排行榜单条目。"""

    name: str = Field(description="课题组或用户名")
    gpuHour: float = Field(description="GPU 卡时消耗")
    cpuHour: float = Field(description="CPU 核时消耗")


class ComputeJobItemResponse(BaseModel):
    """统一的算力任务行视图（训练作业 / 开发实例 / 工作流）。"""

    id: str = Field(description="任务 ID")
    name: str = Field(description="任务名称")
    kind: str = Field(description="任务类型：训练作业 / 开发实例 / 工作流")
    state: str = Field(description="任务状态")
    owner: str = Field(description="归属用户名/工号")
    ownerName: str = Field(description="归属人显示名")
    group: str = Field(description="资源组/队列")
    cpu: int | float | str | None = Field(default=None, description="CPU 核数")
    gpu: int | float | str | None = Field(default=None, description="加速卡数")
    cardModel: str = Field(description="加速卡型号")
    environment: str = Field(description="运行环境/框架")
    image: str = Field(description="使用镜像")
    queue: str = Field(description="队列名称")
    priority: int | str | None = Field(default=None, description="优先级")
    runtime: int | float | str | None = Field(default=None, description="运行时长")
    created: str = Field(description="创建时间（北京时间）")
    updated: str = Field(description="更新时间（北京时间）")


class ComputeResourceDashboardResponse(BaseModel):
    """资源驾驶舱聚合区块。"""

    scope: str = Field(description="作用域")
    counts: ComputeJobCountsResponse = Field(description="任务类型分布")
    stats: ComputeJobStatsResponse = Field(description="训练任务统计")
    rankings: list[ComputeRankingItemResponse] = Field(description="课题组卡时排行")
    jobs: list[ComputeJobItemResponse] = Field(description="任务列表")


class ComputeResourcesResponse(BaseModel):
    """管理员算力资源总览响应。"""

    sections: dict[str, UpstreamSection] = Field(description="集群卡/节点/利用率分块数据")
    dashboard: ComputeResourceDashboardResponse = Field(description="驾驶舱汇总面板")
    gpu_model: str = Field(description="当前筛选的加速卡型号")
    card_models: list[str] = Field(description="可用加速卡型号列表")
    days: int | None = Field(default=None, description="统计天数")
    as_of: str | None = Field(default=None, description="统计截止时间戳")
    message: str = Field(description="状态或部分缺失说明")
    frontend: dict[str, Any] = Field(description="前端兼容视图数据")


class ComputeRankingsResponse(BaseModel):
    """管理员算力用时排行响应。"""

    items: list[ComputeRankingItemResponse] = Field(description="排行列表")
    total: int = Field(description="总条数")
    scope: str = Field(description="排行维度：department / group")
    days: int = Field(description="统计天数")
    truncated: bool | None = Field(default=None, description="计量流水是否截断")
    message: str = Field(description="状态说明")


class ComputeOverviewResponse(BaseModel):
    """算力服务概览响应。"""

    counts: ComputeJobCountsResponse = Field(description="任务与推理服务计数")
    sections: dict[str, UpstreamSection] = Field(description="训练与推理分块数据")
    job_stats: ComputeJobStatsResponse = Field(description="训练作业汇总")
    jobs: list[ComputeJobItemResponse] = Field(description="算力任务列表")
    message: str = Field(description="状态说明")
    scope: str = Field(description="作用域：self / authorized")
    truncated: bool | None = Field(default=None, description="任务分页是否截断")
    frontend: dict[str, Any] | None = Field(default=None, description="前端兼容视图数据")


class ComputeFaqItemResponse(BaseModel):
    """算力申请常见问题项。"""

    id: str = Field(description="问题标识")
    question: str = Field(description="问题标题")
    answer: str = Field(description="解答内容")
    clicks: int = Field(description="累计阅读点击数")


class ComputeAttachmentsResponse(BaseModel):
    """算力申请模板附件地址。"""

    template: str | None = Field(default=None, description="申请表模板地址")
    estimate: str | None = Field(default=None, description="算力估算表地址")
    commitment: str | None = Field(default=None, description="安全承诺书地址")


class ComputeDeadlinesResponse(BaseModel):
    """算力申请各阶段处理时限说明。"""

    review: str = Field(description="形式审核时限")
    institute: str = Field(description="所内审批时限")
    research: str = Field(description="科研处审批时限")
    activate: str = Field(description="资源开通时限")


class ComputeApplicationResponse(BaseModel):
    """算力申请指引响应。"""

    oa_url: str | None = Field(default=None, description="OA 申请入口地址")
    attachments: ComputeAttachmentsResponse = Field(description="附件下载链接")
    deadlines: ComputeDeadlinesResponse = Field(description="各环节办理时限")
    quota: Any = Field(default=None, description="配额信息（保留字段）")
    pending_applications: Any = Field(default=None, description="待办申请（保留字段）")
    faqs: list[ComputeFaqItemResponse] = Field(description="按热度排序的常见问题列表")


class ComputeFaqClickResponse(BaseModel):
    """算力 FAQ 点击计数响应。"""

    id: str = Field(description="问题标识")
    clicks: int = Field(description="更新后的点击次数")


class ComputeServiceItemResponse(BaseModel):
    """推理服务列表项。"""

    id: str = Field(description="服务 ID")
    name: str = Field(description="服务名称")
    model: str = Field(description="模型标签")
    version: str = Field(description="版本号")
    state: str = Field(description="部署状态")
    replicas: int | str | None = Field(default=None, description="副本数")
    cpu: int | float | str | None = Field(default=None, description="CPU 规格")
    gpu: int | float | str | None = Field(default=None, description="GPU 卡数")
    engine: str = Field(description="推理引擎")
    entry_state: str = Field(description="入口状态")
    owner: str = Field(description="归属人")
    updated: str = Field(description="更新时间（北京时间）")


class ComputeListResponse(BaseModel):
    """算力任务或推理服务分页列表响应。"""

    items: list[ComputeJobItemResponse | ComputeServiceItemResponse] = Field(
        description="当前页记录列表"
    )
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页条数")
    total: int = Field(description="匹配记录总数")
    message: str = Field(description="状态说明")
    truncated: bool = Field(description="上游拉取是否截断")
    frontend: dict[str, Any] = Field(description="前端兼容视图数据")


class ComputeImageItemResponse(BaseModel):
    """算力镜像列表项。"""

    id: str = Field(description="镜像 ID")
    name: str = Field(description="镜像名称")
    size: str = Field(description="镜像大小")
    source: str = Field(description="来源/作者")
    description: str = Field(description="镜像描述")


class ComputeImageListResponse(BaseModel):
    """算力镜像分页列表响应。"""

    items: list[ComputeImageItemResponse] = Field(description="当前页镜像列表")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页条数")
    total: int = Field(description="镜像总数")
    message: str = Field(description="状态说明")
    truncated: bool = Field(description="上游拉取是否截断")


class ComputeJobDetailResponse(BaseModel):
    """算力任务详情响应。"""

    job: ComputeJobItemResponse = Field(description="任务详细信息")
    source: str = Field(description="数据来源标识")


class ComputePodItemResponse(BaseModel):
    """训练作业容器实例项。"""

    podName: str = Field(description="Pod 名称")
    state: str = Field(description="Pod 状态")
    node: str = Field(description="所在节点")
    gpuIds: str = Field(description="分配 GPU ID")
    memory: int | float | str | None = Field(default=None, description="内存规格")


class ComputeJobSectionResponse(BaseModel):
    """训练作业容器、性能或日志子区块响应。"""

    items: list[ComputePodItemResponse | str] = Field(description="容器列表或日志文本块")
    total: int | None = Field(default=None, description="总条数或日志总长度")
    metrics: Any = Field(default=None, description="性能采样指标")
    truncated: bool | None = Field(default=None, description="日志是否截断")
    state: str = Field(description="区块状态：ready / not_connected")
    message: str = Field(description="状态说明")


class PersonalComputeUsageResponse(BaseModel):
    """个人算力计量汇总。"""

    gpuHour: float | None = Field(default=None, description="GPU 卡时消耗")
    cpuHour: float | None = Field(default=None, description="CPU 核时消耗")
    period: str = Field(description="统计时间窗口标签")
    state: str = Field(description="计量状态：ready / empty / not_connected")


class PersonalComputeResponse(BaseModel):
    """个人中心 AIStation 算力用量与近期任务响应。"""

    counts: ComputeJobCountsResponse = Field(description="任务数量统计")
    usage: PersonalComputeUsageResponse = Field(description="算力机时汇总")
    recent_records: list[ComputeJobItemResponse] = Field(description="近期算力任务记录")
    limit: int = Field(description="返回记录条数上限")
    truncated: bool | None = Field(default=None, description="是否截断")
    message: str = Field(description="状态说明")
    frontend: dict[str, Any] = Field(description="前端兼容视图数据")


class ComputeHealthResponse(BaseModel):
    """AIStation 连通性健康检查响应。"""

    ok: bool = Field(description="登录鉴权是否成功")
    error: str | None = Field(default=None, description="失败原因说明")
