"""数据加工统计与数据集目录查询及响应模型。"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, Field

from portal.schemas.common import DaysWindow, PaginationQuery


class DataStatisticsQuery(BaseModel):
    """数据加工统计查询参数。"""

    days: DaysWindow = Field(default=DaysWindow.THIRTY, description="统计天数，仅支持 7 或 30")
    scope: Annotated[str, AfterValidator(str.strip)] = Field(
        default="", description="查询范围：self / platform"
    )


class DataCatalogQuery(PaginationQuery):
    """数据集目录分页筛选查询参数。"""

    scope: str = Field(default="", description="查询范围：self / platform")
    q: Annotated[str, AfterValidator(str.strip)] = Field(
        default="", description="数据集名称、主题或描述关键词"
    )
    type: str = Field(
        default="", description="数据类型中文筛选：全部 / 图像 / 文本 / 问答对 / 结构化表格"
    )


class DataDailyPointResponse(BaseModel):
    """数据加工日统计点。"""

    date: str | None = Field(default=None, description="日期（YYYY-MM-DD）")
    datasets: int | None = Field(default=None, description="数据集数")
    files: int | None = Field(default=None, description="文件数")
    pending: int | None = Field(default=None, description="待处理文件数")
    annotation: int | None = Field(default=None, description="标注量")
    generation: int | None = Field(default=None, description="生成量")
    standard: int | None = Field(default=None, description="标准化数据集数")


class DataEventResponse(BaseModel):
    """数据加工平台动态条目。"""

    date: str = Field(description="发生日期（YYYY-MM-DD）")
    kind: str = Field(description="动态类型中文标签")
    text: str = Field(description="动态标题")
    detail: str = Field(description="动态摘要")
    url: str = Field(description="对象跳转地址")


class DataFrontendResponse(BaseModel):
    """数据加工前端视图字段。"""

    snapshots: list[DataDailyPointResponse] = Field(description="日统计快照列表")
    activities: list[DataEventResponse] = Field(description="动态列表")
    type_distribution: dict[str, Any] = Field(description="数据类型分布")
    top_by_files: list[Any] = Field(description="按文件数排行")
    storage_bytes: int | None = Field(default=None, description="存储占用字节数")
    coverage_from: str | None = Field(default=None, description="数据覆盖起始日期")


class DataStatisticsResponse(BaseModel):
    """数据加工统计响应。"""

    current: DataDailyPointResponse | None = Field(default=None, description="最新有效统计点")
    daily: list[DataDailyPointResponse] = Field(description="日统计序列")
    events: list[DataEventResponse] = Field(description="加工动态事件列表")
    storage_bytes: int | None = Field(default=None, description="总存储字节数")
    coverage_from: str | None = Field(default=None, description="数据覆盖起始日期")
    as_of: str = Field(description="统计截止日期（东八区 YYYY-MM-DD）")
    state: str = Field(description="连通状态：ready / not_connected / missing_employee_no")
    data_source: str = Field(description="数据来源：integration / not_connected")
    frontend: DataFrontendResponse = Field(description="前端视图数据")
    notes: list[Any] = Field(description="上游补充说明")
    message: str | None = Field(default=None, description="未连通或降级提示文案")


class DataCatalogItemResponse(BaseModel):
    """数据集目录条目。"""

    id: str = Field(description="数据集 ID")
    name: str = Field(description="数据集名称")
    type: str = Field(description="数据类型中文标签")
    topic: str = Field(description="主题分类")
    description: str = Field(description="数据集描述")
    files: int = Field(description="文件数")
    pending: int = Field(description="待处理文件数")
    rows: int = Field(description="记录行数")
    standard: bool = Field(description="是否已标准化")
    version: str = Field(description="版本号")
    updated: str = Field(description="最近更新日期")
    source: str = Field(description="来源平台名称")
    access: str = Field(description="访问权限标签")
    status: str = Field(description="数据集状态")
    url: str | None = Field(default=None, description="详情地址")
    apply_url: str | None = Field(default=None, description="申请权限地址")


class DataCatalogResponse(BaseModel):
    """数据集目录分页响应。"""

    items: list[DataCatalogItemResponse] = Field(description="当前页数据集列表")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页条数")
    total: int = Field(description="数据集总数")
    truncated: bool | None = Field(default=None, description="上游拉取是否触及上限截断")
    state: str | None = Field(default=None, description="未连通或缺工号状态标记")
    message: str | None = Field(default=None, description="提示信息")
