"""页面宿主引导数据、版本信息、前端日志上报与健康探针模型。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from portal.schemas.auth import SessionPersonResponse, WhoamiResponse
from portal.schemas.config import PlatformCardResponse


class ClientLogItem(BaseModel):
    """前端错误或性能监控单条日志上报项。"""

    model_config = ConfigDict(extra="allow")

    ts: str | None = Field(default=None, description="客户端时间戳")
    type: str | None = Field(default=None, description="日志类别")
    level: str | None = Field(default=None, description="日志级别")
    message: str | None = Field(default=None, description="错误或事件信息")
    stack: str | None = Field(default=None, description="调用堆栈")
    url: str | None = Field(default=None, description="页面 URL")
    method: str | None = Field(default=None, description="请求方法")
    status: int | float | None = Field(default=None, description="HTTP 状态码")
    duration_ms: int | float | None = Field(default=None, description="耗时（毫秒）")
    name: str | None = Field(default=None, description="指标名称")
    ua: str | None = Field(default=None, description="User-Agent")
    path: str | None = Field(default=None, description="路由路径")
    referrer: str | None = Field(default=None, description="来源页")
    metric: str | None = Field(default=None, description="Web Vitals 指标名")
    value: int | float | None = Field(default=None, description="指标数值")
    rating: str | None = Field(default=None, description="指标评级")


class ClientLogAckResponse(BaseModel):
    """前端日志上报响应。"""

    ok: bool = Field(description="是否接收成功")


class FrontendBootstrapDataResponse(BaseModel):
    """门户前端启动引导数据集。"""

    version: str = Field(description="前端协议版本")
    asof: str = Field(description="东八区当日日期")
    updated_at: str = Field(description="引导生成时间戳")
    person: SessionPersonResponse = Field(description="当前登录人员详情")
    platforms: list[PlatformCardResponse] = Field(description="已启用平台卡片清单")
    legacy: list[dict[str, str]] = Field(description="扩展旧平台入口列表")
    navigation: list[dict[str, str]] = Field(description="左侧导航菜单项")
    research_capabilities: list[dict[str, str]] = Field(description="科研助手能力字典")
    newapi_login: str = Field(description="模型平台登录页地址")
    aistation_login: str = Field(description="算力平台登录页地址")
    newapi: dict[str, Any] = Field(description="模型服务初始占位对象")
    aistation: dict[str, Any] = Field(description="算力服务初始占位对象")
    records: list[Any] = Field(description="办理记录初始占位列表")
    bills: list[Any] = Field(description="账单初始占位列表")
    people: list[Any] = Field(description="人员初始占位列表")
    models: list[Any] = Field(description="模型初始占位列表")
    model_usage: list[Any] = Field(description="模型用量初始占位列表")
    model_logs: list[Any] = Field(description="模型日志初始占位列表")
    demo_keys: list[Any] = Field(description="密钥初始占位列表")
    compute_jobs: list[Any] = Field(description="算力任务初始占位列表")
    compute_services: list[Any] = Field(description="推理服务初始占位列表")
    datasets: list[Any] = Field(description="数据集初始占位列表")
    snapshots: list[Any] = Field(description="统计快照初始占位列表")
    activities: list[Any] = Field(description="动态初始占位列表")
    manuals: list[Any] = Field(description="手册初始占位列表")
    messages: list[Any] = Field(description="消息初始占位列表")
    operation_logs: list[Any] = Field(description="日志初始占位列表")
    agents: list[Any] = Field(description="智能体初始占位列表")
    research_papers: list[Any] = Field(description="文献初始占位列表")
    knowledge_pages: list[Any] = Field(description="知识页初始占位列表")
    research_snapshots: list[Any] = Field(description="科研趋势初始占位列表")
    research_usage: list[Any] = Field(description="科研用量初始占位列表")


class FrontendBootstrapResponse(BaseModel):
    """前端引导接口响应体。"""

    identity: WhoamiResponse = Field(description="当前用户身份摘要")
    data: FrontendBootstrapDataResponse = Field(description="前端初始化数据集")


class VersionResponse(BaseModel):
    """服务构建版本信息响应。"""

    version: str = Field(description="应用版本号")
    commit: str = Field(description="Git 提交哈希")
    build_time: str = Field(description="构建时间")
    release_time: str = Field(description="发布时间")


class HealthResponse(BaseModel):
    """服务健康探针响应。"""

    ok: bool = Field(description="数据库与 Redis 是否健康")
    service: str = Field(description="服务标识")
    authentication: str = Field(description="当前启用的认证模式")
