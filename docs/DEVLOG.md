# `portal-backend` 开发日志（DEVLOG）

> 本日志用于持续记录 AI4S 统一门户新后端工程的实施进度、已定关键决策与待办事项。每次开启新会话应先查看第 1 节“当前状态总览”，每完成一个阶段或重大调整后在此追加记录。

---

## 1. 当前状态总览

- **当前阶段**：设计阶段完成，工程建档收尾，待进入 **Step 2：工程骨架、配置与基础设施/ORM 基线**
- **最近更新**：`2026-11-26`

| 阶段 | 内容摘要 | 状态 | 对应依据 / 交付物 |
| :--- | :--- | :--- | :--- |
| **Step 0** | 原项目全量审计、前端视图与回归用例核验 | ✅ 已完成 | 原工程只读勘察报告 & `03` 契约校准 |
| **Step 1** | 编写总体架构、数据库设计、接口契约三大设计文档 | ✅ 已完成 | [01-总体架构](01-总体架构与技术方案.md) / [02-数据库](02-数据库设计与迁移方案.md) / [03-接口契约](03-接口契约与模块详细设计.md) |
| **Pre-Start** | 建立项目持久化提示词与可查询开发日志 | ✅ 已完成 | [AGENTS.md](../AGENTS.md)、`docs/DEVLOG.md` |
| **Step 2** | 工程骨架（`pyproject.toml`、`uv`、`.env.example`、`core/*`、`db/models.py`、Alembic `0001`、`cli.py`） | ⏸ 待开工 | 等待用户确认开始 |
| **Step 3** | 统一认证、会话与外部平台单点（`auth/*`） | ⬜ 待开始 | 见实施计划 Step 3 |
| **Step 4** | 门户自有业务模块与前端宿主（`modules/*`） | ⬜ 待开始 | 见实施计划 Step 4 |
| **Step 5** | 五大外部平台异步适配层（`integrations/*`） | ⬜ 待开始 | 见实施计划 Step 5 |
| **Step 6** | 老库 ETL 数据迁移脚本与 Docker/Nginx 交付编排 | ⬜ 待开始 | `scripts/migrate_from_v1.py`、`Dockerfile`、`docker-compose.yml` |
| **Step 7** | 静态门禁、自动化测试套件与容器构建验收 | ⬜ 待开始 | `ruff`、`mypy`、`pytest`、`docker compose config` |

---

## 2. 已确认的关键设计与业务口径台账

1. **工程独立与前端零修改**：新后端建于 `portal-backend`，`../portal-project` 全目录保持只读；原前端 Vue 3 源码不动，按构建产物复用。
2. **技术选型与中间件**：Python 3.11+、FastAPI、SQLAlchemy 2.0 Async + `asyncmy` + Alembic、`redis:7-alpine`（会话/限流/隔离缓存/锁/上游会话）、`httpx` + `tenacity`、`Authlib`、`pwdlib[argon2]`、`cryptography`（`Fernet`）、`slowapi`、`structlog` + `asgi-correlation-id`。
3. **部署与存储形态**：`auth` + `business` 收拢为单一 `portal` 容器；外部 MySQL 8 为主（另附 `--profile local-db` 可选本地库）；`news_assets` 图片二进制写入 Docker Volume 目录（`NEWS_ASSETS_DIR`），数据库仅保存元数据与 `sha256` 相对路径。
4. **数据库与迁移策略**：从 0 设计 18 张业务表；废弃死表、旧会话/状态表与假数据表；通过 `scripts/migrate_from_v1.py` 只读抽取老库真实数据清洗加密后导入。
5. **契约与边界拍板**：
   - OIDC/MSSO 继续使用外部已部署桥；
   - `frontend-bootstrap` 返回真实用户与数据库平台，无 `demo_data.json` 假人假账单；未接通科研/数据时返回 `not_connected`、空数组与有效的东八区今日 `as_of`；
   - Dify 保持现有全员登录可读工作区与个人控制台实时收藏语义（无个人鉴权返回 `503`，不回退共享账号）；
   - NewAPI `reveal_key` 遇到上游 `401`/`403` 返回门户 `403`（不回 `401` 触发前端跳登录页）；
   - `GET /api/v1/operation-logs` **沿用原后端仅 `super_admin` 查全站、其余角色查本人**口径（`2026-11-26` 用户确认）。

---

## 3. 逐日开发记录

### `2026-11-26` — 需求勘察、架构设计与开工前准备
- **已完成**：
  1. 全面审计原项目 `portal-project` 后端路由、数据源适配器、数据库 DDL、Docker/Nginx 编排及 `2026-11-25` / `11-26` 审计核验文档，定位 `portal-project` 源码与前端关键接口字段（含 `cockpit/*`、`model/*`、`personal/*`、`management/*`、`documents/*`、`research/*`）与 8 个核心回归测试契约。
  2. 完成并校准 3 份核心设计文档：
     - `docs/01-总体架构与技术方案.md`（目录规划、选型、`.env` 字典、安全与缺陷根治矩阵）；
     - `docs/02-数据库设计与迁移方案.md`（18 张表 DDL 规范、Redis 8 类键空间、ETL 映射规则）；
     - `docs/03-接口契约与模块详细设计.md`（全部路由契约、错误码、前端兼容修复细则及已确认的 `operation-logs` 口径）。
  3. 新建 `AGENTS.md` 作为会话级自动注入项目规范与文档索引，并建立本 `docs/DEVLOG.md`。
- **下一步计划**：
  - 待用户确认后启动 **Step 2**：创建 `pyproject.toml`、`uv` 环境初始化、`.env.example`、`core/*` 基础设施、18 张表 SQLAlchemy ORM 模型、Alembic `0001_initial_schema.py` 与 `cli.py`。

---

### 更新模板（后续步骤完成时按此格式追加）
```markdown
### `YYYY-MM-DD` — Step X：<阶段标题>
- **完成项**：<核心文件与功能>
- **配置/迁移/接口变更**：<无 / 列出变更及对应文档更新>
- **验证结果**：<`uv run ruff check .` / `mypy` / `pytest` 实测命令与结果摘要>
- **遗留与下一步**：<阻塞项或下一阶段任务>
```
