"""科研助手查询与响应模型。"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, Field

from portal.schemas.common import DaysWindow


class ResearchOverviewQuery(BaseModel):
    """科研助手概览查询参数。"""

    days: DaysWindow = Field(default=DaysWindow.THIRTY, description="统计天数，仅支持 7 或 30")
    scope: Annotated[str, AfterValidator(str.strip)] = Field(
        default="", description="查询范围：self / platform"
    )


class ResearchStatsOverviewResponse(BaseModel):
    """科研助手核心指标汇总。"""

    literature: int = Field(description="文献总数")
    compiled: int = Field(description="已编译文献数")
    knowledge_pages: int = Field(description="知识页数量")
    pending: int = Field(description="待处理文献数")


class ResearchDailyPointResponse(BaseModel):
    """科研助手每日文献增量快照。"""

    date: str = Field(description="日期（YYYY-MM-DD）")
    added: int | None = Field(default=None, description="当日新增文献数（未覆盖区间为 null）")
    compiled: int | None = Field(default=None, description="当日编译文献数（未覆盖区间为 null）")


class ResearchPaperResponse(BaseModel):
    """科研文献列表项。"""

    id: str = Field(description="文献 ID")
    name: str = Field(description="文献标题")
    source: str = Field(description="导入来源标签")
    created: str = Field(description="导入日期（YYYY-MM-DD）")
    compiled: str | None = Field(default=None, description="首次编译日期")
    updated: str = Field(description="最近更新日期")
    state: str = Field(description="编译状态：已编译 / 待处理")


class ResearchUsagePointResponse(BaseModel):
    """科研能力按日完成任务数。"""

    date: str = Field(description="日期（YYYY-MM-DD）")
    capability: str = Field(description="能力编码")
    completed: int | None = Field(default=None, description="当日完成次数")


class ResearchKnowledgePageResponse(BaseModel):
    """论文知识页摘要。"""

    id: str = Field(description="知识页 ID")
    name: str = Field(description="知识页标题")
    papers: list[str] = Field(description="关联文献 ID 列表")


class ResearchEfficiencyResponse(BaseModel):
    """科研能力累计与本月提效统计。"""

    name: str = Field(description="能力名称")
    total: int = Field(description="累计处理量")
    month: int = Field(description="本月处理量")
    unit: str = Field(description="计量单位")


class ResearchFrontendResponse(BaseModel):
    """科研助手前端展示聚合字段。"""

    research_papers: list[ResearchPaperResponse] = Field(description="文献列表")
    knowledge_pages: list[ResearchKnowledgePageResponse] = Field(description="知识页列表")
    research_snapshots: list[ResearchDailyPointResponse] = Field(description="日增量趋势")
    research_usage: list[ResearchUsagePointResponse] = Field(description="能力使用趋势")
    research_efficiency: list[ResearchEfficiencyResponse] = Field(description="能力效率统计")
    research_team_rankings: list[Any] = Field(description="团队排行（保留字段）")
    coverage_from: str | None = Field(default=None, description="数据覆盖起始日期")


class ResearchOverviewResponse(BaseModel):
    """科研助手概览与驾驶舱响应。"""

    overview: ResearchStatsOverviewResponse = Field(description="核心指标汇总")
    literature_daily: list[ResearchDailyPointResponse] = Field(description="文献日增量列表")
    source_distribution: dict[str, int] = Field(description="按导入来源统计分布")
    recent_literature: list[ResearchPaperResponse] = Field(description="近期更新文献（最多 6 篇）")
    capability_statistics: list[ResearchUsagePointResponse] = Field(description="能力按日完成统计")
    capabilities: list[dict[str, str]] = Field(description="科研能力字典")
    coverage_from: str | None = Field(default=None, description="数据覆盖起始日期")
    frontend: ResearchFrontendResponse = Field(description="前端视图数据")
    as_of: str = Field(description="统计截止日期（东八区 YYYY-MM-DD）")
    state: str = Field(description="连通状态：ready / not_connected / missing_employee_no")
    data_source: str = Field(description="数据来源：integration / not_connected")
    message: str | None = Field(default=None, description="未连通或降级提示文案")
