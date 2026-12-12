"""门户静态枚举、角色定义、平台目录默认模板与能力字典。"""

from __future__ import annotations

from typing import TypedDict

ROLES: dict[str, str] = {
    "super_admin": "超级管理员",
    "admin": "系统管理员",
    "department_lead": "部门负责人",
    "group_lead": "课题组负责人",
    "researcher": "科研人员",
}

ROLE_DESCRIPTIONS: dict[str, str] = {
    "super_admin": "受保护的超级管理员，拥有全部管理权限与全站数据范围。",
    "admin": "人员、角色、配置、文档与审计的完整管理权限；业务页按本人范围。",
    "department_lead": "部门负责人；本期模块权限与科研人员相同，部门数据范围尚未启用。",
    "group_lead": "预留角色；本期模块权限与科研人员相同，课题组数据范围尚未启用。",
    "researcher": "使用业务平台、个人中心与文档阅读。",
}

# 院统一认证职务编号 → 显示名；仅展示前半段且去掉括号说明。
JOB_TITLES: dict[str, str] = {
    "P010": "院党委书记",
    "A010": "院长",
    "A030": "其他院领导",
    "A110": "部门-部长/主任",
    "A120": "部门-副部长/副主任",
    "R110": "研究所-所长/主持工作副所长",
    "R130": "研究所-副所长",
    "R210": "研究所-研究室主任（含主持工作副主任）",
    "R150": "研究所-所办主任（含主持工作副主任）",
    "R160": "研究所-所办副主任",
    "R215": "研究所-研究室副主任",
}

# 登录时按职务编号授予门户角色；多编号跨级别时取权限较高者。
JOB_TITLE_ROLES: dict[str, str] = {
    "P010": "admin",
    "A010": "admin",
    "A030": "admin",
    "A110": "department_lead",
    "A120": "department_lead",
    "R110": "department_lead",
    "R130": "department_lead",
    "R210": "group_lead",
    "R150": "group_lead",
    "R160": "group_lead",
    "R215": "group_lead",
}
JOB_TITLE_ROLE_PRIORITY: tuple[str, ...] = ("admin", "department_lead", "group_lead")

DEFAULT_MESSAGE_TYPES: list[str] = [
    "任务通知",
    "审批提醒",
    "申请结果",
    "申请进度",
    "系统公告",
]

DEFAULT_NEWS_CATEGORIES: tuple[tuple[str, str, int], ...] = (
    ("notice", "公告", 10),
    ("training", "培训", 20),
    ("activity", "活动", 30),
    ("info", "资讯", 40),
)

RESEARCH_CAPABILITIES: list[dict[str, str]] = [
    {"id": "chart", "name": "图表解析", "basis": "SR01—03"},
    {"id": "methods", "name": "方法学撰写", "basis": "SR04—06"},
    {"id": "summary", "name": "文献摘要", "basis": "SR07—08"},
    {"id": "polish", "name": "语言润色", "basis": "SR09—10"},
    {"id": "plans", "name": "实验方案生成", "basis": "SR11"},
    {"id": "analysis", "name": "论文知识库分析", "basis": "SR15—19"},
]

LEGACY_EXTENSIONS: list[dict[str, str]] = [
    {"name": "SkillHub", "slug": "skillhub", "description": "员工原版技能市场入口"},
    {"name": "MCPHub", "slug": "mcphub", "description": "员工原版MCP服务入口"},
    {"name": "在线教育", "slug": "edu", "description": "员工原版课程入口"},
]

NAVIGATION_ITEMS: list[dict[str, str]] = [
    {"id": "services", "label": "应用中心", "route": "services/all"},
    {"id": "cockpit", "label": "整体驾驶舱", "route": "employee/cockpit/overview"},
    {"id": "compute", "label": "算力服务", "route": "compute/overview"},
    {"id": "newapi", "label": "模型服务", "route": "model/overview"},
    {"id": "assistant", "label": "科研助手", "route": "research/overview"},
    {"id": "datacraft", "label": "数据加工", "route": "data/stats"},
    {"id": "agentlab", "label": "智能体广场", "route": "agent/apps"},
]

DOCUMENT_MODULES: set[str] = {
    "global",
    "compute",
    "model",
    "research",
    "data",
    "agent",
    "personal",
    "skillhub",
    "mcphub",
    "edu",
}


class FeatureTemplate(TypedDict):
    feature_code: str
    name: str
    description: str
    ref_label: str


class PlatformTemplate(TypedDict):
    code: str
    frontend_id: str
    slug: str
    name: str
    short_name: str
    color: str
    summary: str
    ref_label: str
    state: str
    enabled: int
    auth_label: str
    sort_order: int
    features: list[FeatureTemplate]


DEFAULT_PLATFORMS: list[PlatformTemplate] = [
    {
        "code": "research",
        "frontend_id": "assistant",
        "slug": "assistant",
        "name": "科研助手",
        "short_name": "科研助手",
        "color": "blue",
        "summary": "从文献阅读到实验表达，为日常科研提供辅助。",
        "ref_label": "总集第1部分 1—19",
        "state": "not_connected",
        "enabled": 1,
        "auth_label": "SSO / 集成令牌",
        "sort_order": 10,
        "features": [
            {
                "feature_code": "chart",
                "name": "图表解析",
                "description": "识别图表、统计分析与结果描述",
                "ref_label": "SR01—03",
            },
            {
                "feature_code": "methods",
                "name": "方法学撰写",
                "description": "匹配实验模板，校对术语并导出",
                "ref_label": "SR04—06",
            },
            {
                "feature_code": "summary",
                "name": "文献摘要",
                "description": "导入文献并提取目的、方法和结论",
                "ref_label": "SR07—08",
            },
            {
                "feature_code": "polish",
                "name": "语言润色",
                "description": "优化学术表达，检查语法与拼写",
                "ref_label": "SR09—10",
            },
            {
                "feature_code": "plans",
                "name": "实验方案",
                "description": "依据研究目标与约束生成候选方案",
                "ref_label": "SR11",
            },
            {
                "feature_code": "analysis",
                "name": "论文知识库",
                "description": "论文编译、多文献分析与来源追溯",
                "ref_label": "SR12—19",
            },
        ],
    },
    {
        "code": "data",
        "frontend_id": "data",
        "slug": "datacraft",
        "name": "数据知识加工平台",
        "short_name": "数据加工",
        "color": "green",
        "summary": "发现数据成果，衔接数据建设、解析、标注和共享。",
        "ref_label": "总集第2部分 1—34",
        "state": "not_connected",
        "enabled": 1,
        "auth_label": "OIDC / 集成令牌",
        "sort_order": 20,
        "features": [
            {
                "feature_code": "catalog",
                "name": "数据集目录与申请",
                "description": "统一编目、查看详情，按授权申请使用",
                "ref_label": "DT06—08、32—33",
            },
            {
                "feature_code": "create",
                "name": "新建数据集",
                "description": "填写需求、规划数据并接入原始语料",
                "ref_label": "DT09—15",
            },
            {
                "feature_code": "clean",
                "name": "文本清洗",
                "description": "去重、质量过滤、脱敏与格式标准化",
                "ref_label": "DT19",
            },
            {
                "feature_code": "parse",
                "name": "文档解析",
                "description": "PDF、Excel、Word解析及知识片段生成",
                "ref_label": "DT21—24",
            },
            {
                "feature_code": "annotate",
                "name": "标注与审核",
                "description": "问答对及图像标注，审核与版本发布",
                "ref_label": "DT25—30",
            },
            {
                "feature_code": "model-lab",
                "name": "模型实验室",
                "description": "进入源平台试用已上架模型",
                "ref_label": "DT01",
            },
        ],
    },
    {
        "code": "compute",
        "frontend_id": "compute",
        "slug": "aist",
        "name": "智算调度平台",
        "short_name": "智算调度",
        "color": "purple",
        "summary": "连接在线开发、模型训练与推理服务，查看资源使用。",
        "ref_label": "总集第3部分 1—22",
        "state": "not_connected",
        "enabled": 1,
        "auth_label": "OIDC",
        "sort_order": 30,
        "features": [
            {
                "feature_code": "develop",
                "name": "在线开发",
                "description": "在源平台启动Jupyter、Webshell等开发环境",
                "ref_label": "CP05",
            },
            {
                "feature_code": "train",
                "name": "模型训练",
                "description": "进入分布式训练、弹性任务及容错能力",
                "ref_label": "CP06—08",
            },
            {
                "feature_code": "inference",
                "name": "推理服务",
                "description": "在源平台部署、编排与管理推理服务",
                "ref_label": "CP10—15",
            },
            {
                "feature_code": "monitor",
                "name": "资源监控",
                "description": "查看资源池、节点和加速卡运行情况",
                "ref_label": "CP16—20、22",
            },
            {
                "feature_code": "billing",
                "name": "用量与账单",
                "description": "按资源组、用户与任务查询源账单",
                "ref_label": "CP21",
            },
        ],
    },
    {
        "code": "agent",
        "frontend_id": "agent",
        "slug": "agentlab",
        "name": "应用开发智能体平台",
        "short_name": "智能体开发",
        "color": "orange",
        "summary": "使用已发布应用，进入低代码开发与知识库管理。",
        "ref_label": "总集第4部分 1—35",
        "state": "not_connected",
        "enabled": 1,
        "auth_label": "OIDC + 会话桥",
        "sort_order": 40,
        "features": [
            {
                "feature_code": "apps",
                "name": "智能体应用",
                "description": "通过院内发布链接使用获授权应用",
                "ref_label": "AG32、35",
            },
            {
                "feature_code": "recent",
                "name": "最近会话",
                "description": "回访最近使用的应用及原会话",
                "ref_label": "AG06",
            },
            {
                "feature_code": "develop",
                "name": "低代码开发",
                "description": "模型、提示词、工具与工作流配置",
                "ref_label": "AG01—02、27—30",
            },
            {
                "feature_code": "knowledge",
                "name": "知识库管理",
                "description": "文档接入、解析分片与知识问答",
                "ref_label": "AG03、08—12、18—19",
            },
            {
                "feature_code": "workspace",
                "name": "工作空间",
                "description": "按课题组管理成员及角色",
                "ref_label": "AG22—26",
            },
            {
                "feature_code": "runtime",
                "name": "应用运行信息",
                "description": "按工作空间查看调用、响应与日志",
                "ref_label": "AG33—34",
            },
        ],
    },
    {
        "code": "model",
        "frontend_id": "model",
        "slug": "newapi",
        "name": "模型服务",
        "short_name": "模型服务",
        "color": "teal",
        "summary": "大模型网关、令牌管理与用量审计。",
        "ref_label": "",
        "state": "not_connected",
        "enabled": 0,
        "auth_label": "OIDC",
        "sort_order": 50,
        "features": [],
    },
    {
        "code": "bridge",
        "frontend_id": "bridge",
        "slug": "bridge",
        "name": "院 OIDC 桥",
        "short_name": "OIDC 桥",
        "color": "slate",
        "summary": "全院统一认证与 OIDC 授权服务。",
        "ref_label": "",
        "state": "not_connected",
        "enabled": 0,
        "auth_label": "OIDC",
        "sort_order": 90,
        "features": [],
    },
]
