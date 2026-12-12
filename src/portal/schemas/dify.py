"""智能体广场（Dify）查询与响应模型。"""

from __future__ import annotations

from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, Field

from portal.schemas.common import PaginationQuery

ItemT = TypeVar("ItemT")


class AgentListQuery(PaginationQuery):
    """智能体目录查询参数。"""

    section: Literal["published", "mine", "visible"] = Field(
        default="published", description="目录范围：published / mine / visible"
    )
    q: str = Field(default="", description="应用名称或描述关键词")


class AgentAppResponse(BaseModel):
    """Dify 工作区应用标准化视图。"""

    id: str = Field(description="Dify 应用 ID")
    name: str = Field(description="应用名称")
    description: str = Field(description="应用描述")
    mode: str | None = Field(default=None, description="应用模式：chat / agent-chat / workflow 等")
    mode_label: str = Field(description="应用模式中文标签")
    icon: str = Field(description="图标")
    icon_type: str = Field(description="图标类型")
    icon_background: str = Field(description="图标背景色")
    author_name: str = Field(description="作者名")
    created_at: str = Field(description="创建时间（北京时间）")
    updated_at: str = Field(description="更新时间（北京时间）")
    enable_api: bool = Field(description="是否启用 API")
    enable_site: bool = Field(description="是否启用 Web 站点")
    app_url: str = Field(description="应用访问地址")
    tags: list[str] = Field(description="标签列表")
    model_provider: str = Field(description="模型供应商")
    model_name: str = Field(description="模型名称")
    input_count: int = Field(description="输入表单字段数")
    owner: Any = Field(default=None, description="归属者（保留字段）")
    enabled: bool = Field(description="是否启用")
    visibility: str = Field(description="可见范围：workspace")
    published: bool = Field(description="是否已发布")
    is_starred: bool = Field(description="当前用户是否收藏")
    creator_known: bool = Field(description="上游是否提供创建者维度")
    publication_known: bool = Field(description="上游是否提供发布态维度")
    calls: Any = Field(default=None, description="调用次数（保留字段）")
    response: Any = Field(default=None, description="响应耗时（保留字段）")
    workspace_id: str = Field(description="所属工作区 ID")


class AgentFavoriteItemResponse(AgentAppResponse):
    """个人收藏的智能体应用条目。"""

    agent_id: str = Field(description="应用 ID（前端兼容别名）")


class AgentFavoritesResponse(BaseModel):
    """个人智能体收藏列表响应。"""

    items: list[AgentFavoriteItemResponse] = Field(description="收藏的应用列表")
    targets: dict[str, str] = Field(description="应用 ID 到门户外部链接 ID 映射")


class AgentListResponse(BaseModel):
    """智能体应用目录分页响应。"""

    items: list[AgentAppResponse] = Field(description="当前页应用列表")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页条数")
    total: int | None = Field(default=None, description="总条数（维度未知时为 null）")
    coverage: str | None = Field(default=None, description="覆盖说明")


class AgentTemplateItemResponse(BaseModel):
    """Dify 探索模板应用条目。"""

    id: str = Field(description="模板应用 ID")
    name: str = Field(description="模板名称")
    mode: str = Field(description="应用模式")
    description: str = Field(description="模板简介")
    categories: list[str] = Field(description="所属分类列表")
    icon_url: str = Field(description="图标地址")
    can_trial: bool = Field(description="是否支持试用")


class AgentTemplatesResponse(BaseModel):
    """智能体模板列表响应。"""

    items: list[AgentTemplateItemResponse] = Field(description="推荐模板列表")
    categories: list[str] | None = Field(default=None, description="模板分类字典")
    total: int | None = Field(default=None, description="缺失降级时为 null")
    state: str | None = Field(default=None, description="降级状态标识")
    scope: str | None = Field(default=None, description="作用域")
    message: str | None = Field(default=None, description="降级提示说明")
    missing_fields: list[str] | None = Field(default=None, description="缺失字段列表")


class AgentDatasetItemResponse(BaseModel):
    """Dify 知识库条目。"""

    id: Any = Field(description="知识库 ID")
    name: str = Field(description="知识库名称")
    description: str = Field(description="描述")
    document_count: int = Field(description="文档数")
    word_count: int = Field(description="总字数")
    indexing_technique: str = Field(description="索引技术")
    embedding_model: str = Field(description="向量模型")
    app_count: Any = Field(default=None, description="关联应用数")
    url: str = Field(description="知识库管理地址")


class AgentConversationItemResponse(BaseModel):
    """Dify 工作区会话条目。"""

    id: Any = Field(description="会话 ID")
    app_id: str = Field(description="所属应用 ID")
    app_name: str = Field(description="所属应用名称")
    name: str = Field(description="会话名称")
    created_at: str = Field(description="创建时间（北京时间）")
    updated_at: str = Field(description="更新时间（北京时间）")


class AgentWorkflowRunItemResponse(BaseModel):
    """Dify 工作流运行记录条目。"""

    app_id: str = Field(description="所属应用 ID")
    id: Any = Field(description="运行记录 ID")
    app_name: str = Field(description="所属应用名称")
    status: str = Field(description="运行状态")
    created_at: str = Field(description="创建时间（北京时间）")
    elapsed_time: Any = Field(default=None, description="耗时（秒）")


class AgentSectionResponse(BaseModel, Generic[ItemT]):
    """智能体工作区快照中的分块视图。"""

    items: list[ItemT] = Field(description="分块数据列表")
    total: int | None = Field(default=None, description="总条数")
    state: str = Field(description="区块状态：ready / partial / not_connected")
    scope: str = Field(description="数据作用域")
    coverage: str | None = Field(default=None, description="覆盖说明")
    message: str | None = Field(default=None, description="降级说明")
    missing_fields: list[str] | None = Field(default=None, description="缺失字段")


class AgentSnapshotResponse(BaseModel):
    """智能体工作区全量快照响应。"""

    apps: AgentSectionResponse[AgentAppResponse] = Field(description="工作区应用区块")
    datasets: AgentSectionResponse[AgentDatasetItemResponse] = Field(description="工作区知识库区块")
    conversations: AgentSectionResponse[AgentConversationItemResponse] = Field(
        description="工作区会话区块"
    )
    workflow_runs: AgentSectionResponse[AgentWorkflowRunItemResponse] = Field(
        description="工作流运行记录区块"
    )
    targets: dict[str, str] = Field(description="应用 ID 到外部链接 ID 映射")
    model_ready: bool = Field(description="工作区是否已配置模型供应商")
    records: list[Any] = Field(description="保留记录占位")


class AgentSubsectionResponse(BaseModel):
    """智能体会话或知识库子视图响应。"""

    items: list[AgentConversationItemResponse | AgentDatasetItemResponse] = Field(
        description="子视图数据列表"
    )
    total: int = Field(description="总条数")
    state: str = Field(description="区块状态：ready / partial")
    scope: str = Field(description="数据作用域")
    coverage: str = Field(description="覆盖说明")
