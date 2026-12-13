# `portal-backend` 开发日志（DEVLOG）

> 本日志用于持续记录 AI4S 统一门户新后端工程的实施进度、已定关键决策与待办事项。每次开启新会话应先查看第 1 节“当前状态总览”，每完成一个阶段或重大调整后在此追加记录。

---

## 1. 当前状态总览

- **当前阶段**：已完成全部 **Step 0–7**（含老库只读迁新 ETL、单后端容器编排与全量静态/契约测试验收）
- **最近更新**：`2026-12-14`

| 阶段 | 内容摘要 | 状态 | 对应依据 / 交付物 |
| :--- | :--- | :--- | :--- |
| **Step 0** | 原项目全量审计、前端视图与回归用例核验 | ✅ 已完成 | 原工程只读勘察报告 & `03` 契约校准 |
| **Step 1** | 编写总体架构、数据库设计、接口契约三大设计文档 | ✅ 已完成 | [01-总体架构](01-总体架构与技术方案.md) / [02-数据库](02-数据库设计与迁移方案.md) / [03-接口契约](03-接口契约与模块详细设计.md) |
| **Pre-Start** | 建立项目持久化提示词与可查询开发日志 | ✅ 已完成 | [AGENTS.md](../AGENTS.md)、`docs/DEVLOG.md` |
| **Step 2** | 工程骨架（`pyproject.toml`、`uv`、`.env.example`、`core/*`、`db/models.py`、Alembic `0001`、`cli.py`） | ✅ 已完成 | `src/portal/core/*`、`src/portal/db/*`、`alembic/`、`tests/test_core_and_models.py` |
| **Step 3** | 统一认证、会话与外部平台单点（`auth/*`） | ✅ 已完成 | `src/portal/auth/*`、`src/portal/main.py`、`tests/test_auth.py` |
| **Step 4** | 门户自有业务模块与前端宿主（`modules/*`） | ✅ 已完成 | `src/portal/modules/{config,users,news,about,documents,personal,web}/*` |
| **Step 5** | 五大外部平台异步适配层（`integrations/*`） | ✅ 已完成 | `src/portal/integrations/{base,newapi,aistation,dify,research_data}/*` |
| **Step 6** | 老库 ETL 数据迁移脚本与 Docker/Nginx 交付编排 | ✅ 已完成 | `scripts/migrate_from_v1.py`、`Dockerfile`、`docker-compose.yml`、`docker/*` |
| **Step 7** | 静态门禁、自动化测试套件与容器编排验收 | ✅ 已完成 | `ruff`、`mypy`、`pytest`（24 passed）、`docker compose config`、原仓零改动核验 |

---

## 2. 已确认的关键设计与业务口径台账

1. **工程独立与前端零修改**：新后端建于 `portal-backend`，`../portal-project` 全目录保持只读；原前端 Vue 3 源码不动，按构建产物复用。
2. **技术选型与中间件**：Python 3.11+、FastAPI、SQLAlchemy 2.0 Async + `asyncmy` + Alembic、`redis:7-alpine`（会话/限流/隔离缓存/锁/上游会话）、`httpx` + `tenacity`、`joserfc`（RS256 验签与 JWKS）、`pwdlib[argon2]`、`cryptography`（`Fernet`）、`slowapi`、`structlog` + `asgi-correlation-id`。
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

### 2026-12-14 认证请求超时参数

- 修复 Ruff ASYNC109，将 auth_http_request 的内部参数及六处调用改为 timeout_seconds，保留 HTTPX 的 timeout 参数及原超时值。复测 Ruff 通过，mypy 检查 75 个源文件通过，pytest 17 项通过。

### 2026-12-14 框架原生写法优化

- 文档导入在事务开始时锁定一次系统配置，逐篇更新沿用该对象，保留单篇版本、全库修订号和审计记录。
- 文档列表按模块和类型筛选，无关键词时使用 SQL 计数和分页。有关键词时保留标题与正文拼接后的 casefold 匹配，仅序列化当前页。导出和导入回执仍返回全量。
- 个人办理记录使用 slice_page_items，汇总仍基于全部记录。
- 单主键锁定查询改用 AsyncSession.get 并指定 with_for_update=True。非主键条件查询不变。
- 新闻图片引用检查流式读取候选正文，命中即返回并在 finally 中关闭结果集。
- 文档查询 q、个人首页与办理记录 scope 使用 Pydantic 字段校验去除首尾空白。
- 合并验证通过。SQLite 与 FakeRedis 隔离测试覆盖三篇导入仅一次配置锁查询、版本递增、失败回滚、分页与导出、全量统计、图片可见性与游标关闭、字段清洗。五类模型的 MySQL 查询均生成 FOR UPDATE，未测试真实并发锁竞争或性能。

### 2026-12-14 HTTPX 测试请求的 Cookie 传递

- `issue_auth_headers` 分别返回读取和写入请求头。四个测试模块的 36 处认证请求改为显式传递 Cookie 请求头，写请求保留 Origin、CSRF 和原有 If-Match 条件，匿名请求不变。
- 首次测试发现消息全部已读请求的参数替换错误。修正为 `headers=write_headers` 后，`uv run pytest -q` 复测结果为 `17 passed in 3.37s`，原 36 条 HTTPX 弃用警告均未再出现。

### 2026-12-14 Pydantic 模型复用

- 公开和管理端新闻详情分别复用对应列表项的字段映射，单独补充详情字段。列表处理未改动。
- 平台配置快照读写改用 `PlatformsResponse` 整体验证和序列化，保留缓存失效回源和原有服务返回类型。
- 按要求暂未测试或验证。

### 2026-12-14 HTTPX 认证请求连接池复用

- OIDC 两处、平台 SSO 四处请求改用 `auth_http_request`。优先使用注入客户端，其次复用应用共享连接池，未启用时按次创建并关闭临时客户端。
- 保留各请求的超时、编码和异常处理，不引入平台 GET 重试。ES 日志未改动。本轮未测试或验证。

### 2026-12-14 查询参数清洗

- 新闻、操作日志、人员、数据加工和科研助手的 11 个查询字段改用 Pydantic `AfterValidator(str.strip)`，移除路由和服务中对应的手动清洗及三处查询模型重建。保留原有搜索匹配和分页规则。
- 按要求暂未测试或验证。

### `2026-11-26` — 需求勘察、架构设计与开工前准备
- **已完成**：
  1. 全面审计原项目 `portal-project` 后端路由、数据源适配器、数据库 DDL、Docker/Nginx 编排及 `2026-11-25` / `11-26` 审计核验文档，定位 `portal-project` 源码与前端关键接口字段（含 `cockpit/*`、`model/*`、`personal/*`、`management/*`、`documents/*`、`research/*`）与 8 个核心回归测试契约。
  2. 完成并校准 3 份核心设计文档：
     - `docs/01-总体架构与技术方案.md`（目录规划、选型、`.env` 字典、安全与缺陷根治矩阵）；
     - `docs/02-数据库设计与迁移方案.md`（18 张表 DDL 规范、Redis 8 类键空间、ETL 映射规则）；
     - `docs/03-接口契约与模块详细设计.md`（全部路由契约、错误码、前端兼容修复细则及已确认的 `operation-logs` 口径）。
  3. 新建 `AGENTS.md` 作为会话级自动注入项目规范与文档索引，并建立本 `docs/DEVLOG.md`。
- **下一步计划**：
  - 进入 **Step 3**：实现 `src/portal/auth/*`（Redis 滑动会话、OIDC PKCE/JWKS、MSSO 兼容、本地管理员防爆破、`bind_user` 身份隔离及全平台 SSO 单点）。

### `2026-11-26` — Step 2：工程骨架、基础设施与 18 张表数据基线
- **完成项**：
  - 初始化 `pyproject.toml`、`uv.lock`（Python 3.12.11 虚拟环境）与统一 `.env.example`。
  - 实现基础设施层 `src/portal/core/`：`config.py`（Pydantic Settings 唯一静态配置 + `prod` 强密钥守卫）、`crypto.py`（`Fernet` 加密 + `pwdlib[argon2]` 哈希及老库 PBKDF2 无感升级验证）、`db.py`（AsyncEngine / UTC 时间工具）、`redis.py`（`GETDEL` 消费、Lua 释放锁及 Pure-Python FakeRedis 回退、熔断器）、`security.py`（`Origin/Referer`、CSRF、`If-Match`、`safe_return_to`）、`limiter.py`（受信任代理真实 IP 解析 + `slowapi`）、`logging.py`（`structlog` + `asgi-correlation-id`）、`responses.py`（统一封套、`ETag` 与全局异常映射）、`constants.py`。
  - 完成 18 张全新业务表 ORM（`src/portal/db/models.py`）、`alembic/versions/0001_initial_schema.py`、默认中心概况 `src/portal/modules/about/defaults.py` 及幂等引导工具 `src/portal/cli.py`。
- **配置/迁移/接口变更**：
  - 为确保 18 张表在 MySQL 8 与内存 SQLite 测试间 DDL 一致且支持联合唯一索引，将 `docs/02-数据库设计与迁移方案.md` 中的 `user_auth_identities.issuer_hash` 调整为 ORM `before_insert`/`before_update` 事件写入 `SHA256(issuer)` 至 `BINARY(32)`，其余契约与文档完全一致。
- **验证结果**：
  - `uv run ruff check .`：通过（0 errors）。
  - `uv run mypy src`：通过（18 source files，0 issues）。
  - `uv run pytest -v`：7 passed in 0.92s（覆盖配置校验、Fernet 与 PBKDF2→Argon2 升级、Redis 原子状态/锁/熔断、18 张表 MySQL DDL 编译、身份隔离约束、Bootstrap 幂等性及 Alembic `upgrade head` 全表核对）。
  - `uv run alembic upgrade head --sql`（MySQLImpl）：成功生成全套 18 张表及 `alembic_version` DDL。
- **遗留与下一步**：
  - 进入 **Step 4**。

### `2026-11-26` — Step 3：统一认证、Redis 会话与外部平台单点（`auth/*`）
- **完成项**：
  - 实现 `src/portal/auth/`：`templates.py`（自包含登录页 `/start`、管理员登录页 `/admin-login`、错误页、平台确认页与 `/sso-assets/*`，彻底脱离旧 `src/portal/app.py`）、`oidc.py`（异步 `httpx` + Redis 缓存发现/JWKS + `joserfc` RS256 验签与 PKCE）、`msso.py`（异步 MSSO 兼容）、`sso_platforms.py`（结合 DB 动态配置构造 NewAPI/AIStation/Dify/Research/DataHub/SkillHub/MCPHub/Edu 单点入口）、`service.py`（`local_password` 隔离验证 + PBKDF2→Argon2 无感升级、`bind_sso_user` 身份强隔离与工号变更同事务撤销下游凭据 + 审计 IP 落库）、`session.py`（Redis 滑动空闲续期 + 绝对有效期 + `authz_revision` 实时校验 + Origin/CSRF 依赖）、`router.py` 与 `src/portal/main.py`（ASGI 工厂装配、`CorrelationIdMiddleware`、`slowapi`、全局异常处理）。
  - 消除启动模块导入提前触发配置校验的隐患，并修复 `AISTATION_PORTAL_BASE` 空值默认优先级，避免覆盖单独配置的 `AISTATION_BASE`。
  - 补全 `pyproject.toml` 显式依赖 `joserfc>=1.0.0`，并将全局响应改为 `orjson.dumps` 直接返回，消除 FastAPI/Authlib 弃用告警。
- **验证结果**：
  - `uv run ruff check .`：通过（0 errors）。
  - `uv run mypy src`：通过（27 source files，0 issues）。
  - `uv run pytest -v`：11 passed in 2.30s，0 warnings（覆盖 `/login`/`/start`/`/sso-assets/*`、本地管理员 CSRF 轮换 + 5 次失败限流 + PBKDF2 自动升级 + 审计 IP、`authz_revision` 会话踢出、OIDC PKCE + RS256 + `GETDEL` 防重放、S04 防合并本地账号、S06 改工号清除凭据、全平台 SSO 别名）。
- **遗留与下一步**：
  - 进入 **Step 5**。

### `2026-11-26` — Step 4：门户自有业务模块与前端宿主（`modules/*`）
- **完成项**：
  - 实现 `src/portal/core/pagination.py`（复用统一分页校验与切片）及业务模块 `src/portal/modules/`：
    - `config`：`/api/v1/platforms`、`/api/v1/admin/settings`（合并 DB + `.env` 运行配置，Redis `portal:config:snapshot` 缓存并在保存时主动清理 + 联动清除 `portal:oidc:*`）。
    - `users`：`/api/v1/admin/people*`、`/api/v1/admin/roles`（禁止赋超管、最后可登录管理员守卫计入 `local_password` 与 SSO/OIDC 管理员、非权限资料修改保持 `authz_revision` 不变、改工号同事务清理 `user_platform_credentials`、解绑旧/演示身份）。
    - `news`：公开栏目/文章/摘要提取/CST-UTC 转换 + 管理状态机（`draft -> offline` 回 400）+ 最后一个可见栏目加锁防删防隐藏 + Docker Volume 原生二进制魔数校验图片落盘去重与 `ETag`/`304` 协商缓存。
    - `about` & `documents`：中心概况默认值与 `If-Match` 维护；文档库保留既有 `title`/`module`/`kind` 不可变与历史版本快照、`export`/`import` 无小体限阻塞恢复。
    - `personal`：真实收件箱、`read-all` 全部未读批量置已读（F20）及确认后的 `super_admin` 查全站审计日志分页。
    - `web`：`/`, `/v2.html`, `/news*`, `/about*`, `/healthz`, `/frontend-assets/*`（阻止 `.vite` 等隐藏点文件返回 404）与 `/api/v1/frontend-bootstrap`（真实身份 + DB 平台 + 空数组占位）。
- **验证结果**：
  - `uv run ruff check .`：通过（0 errors，含 `ASYNC240` 异步文件读取分离校验）。
  - `uv run mypy src`：通过（48 source files，0 issues）。
  - `uv run pytest -v`：17 passed in 3.34s，0 warnings。
- **遗留与下一步**：
  - 推进 **Step 5：五大外部平台异步适配层（`integrations/*`）**。

### `2026-11-26` — Step 5：五大外部平台异步适配层（`integrations/*`）
- **完成项**：
  - 实现异步适配基座 `src/portal/integrations/base.py`：统一 `httpx.AsyncClient`（`follow_redirects=False`、按 `timeout_seconds` 精细超时、`tenacity` 仅 GET 幂等退避重试）、可配 CA/HTTPS 验证、按 `system + scope` 强隔离的 Redis 缓存与上游短时熔断。
  - 实现 `integrations/newapi`：`UserPlatformCredential` Fernet 加密绑定与解绑、多 Worker Redis Fernet 管理员会话、F02 模型筛选非可变深拷贝、F04/F05 `pricing` vs `available` 与个人令牌 `401` 优雅回退、密钥创建 `50B` 校验、明文揭示上游 `POST /api/token/{id}/key` 并将 `401/403` 统一映射为门户 `403`、CSV BOM 防公式注入与流完整性核对、`ModelView.vue` 驾驶舱聚合。
  - 实现 `integrations/aistation`：`gmssl` 国密 SM2 (`C1C2C3 mode=0`)、可配 CA、`Redis` 加密共享 SM2 Token 与单飞锁、F08/F09 任务/计量全量续页、F10 跨训练/开发/工作流时间戳倒序混合、F11 按类型区分容器与日志、F13/F14 `ResourceView.vue` `dashboard` 结构与 `days=7|30` 聚合、S05 缺失工号守卫。
  - 实现 `integrations/dify`：个人 `DifySessionEndpoint` / `SSOBridge` / 个人凭据严格隔离（绝不回退工作区共享账号，未配置个人会话返回 `503`，Dify 未登录 `404` 降级为空收藏）、单次 `401` 重试（修复 F18）、保留草稿实时收藏与 `ExternalAppRef` 同步、`fetch_workspace_snapshot` 数据集局部失败隔离（修复 F19）与无并发 `AsyncSession` 访问冲突的快照聚合。
  - 实现 `integrations/research_data`：`/integration/v1/*` 异步接入与未连通标准空态（有效东八区今日 `YYYY-MM-DD` `as_of` 与空数组 `[]`）。
  - 装配 `src/portal/main.py` 全部集成路由，并通过 `personal/service.py`、`personal/router.py` 挂载 `model_overview` 与 `agent_snapshot` 实时钩子。
- **配置/迁移/接口变更**：无数据库结构或外部契约变更。
- **验证结果**：
  - `uv run ruff check .`：通过（0 errors）。
  - `uv run mypy src`：通过（64 source files，0 issues）。
  - `uv run pytest -v`：23 passed in 14.91s，0 warnings（新增 `test_integrations_newapi.py`、`test_integrations_aistation.py`、`test_integrations_dify_research.py`）。
- **遗留与下一步**：
  - 进入 **Step 6**：编写只读老库迁新库脚本 `scripts/migrate_from_v1.py` 及单容器 `Dockerfile` / `docker-compose.yml` / `nginx/portal.conf`。

### `2026-11-26` — Step 6 & Step 7：老库只读 ETL、单后端容器编排与全量交付验收
- **完成项**：
  - 实现只读老库迁新工具 `scripts/migrate_from_v1.py`：支持 `--source-url`、`--target-url`、`--assets-dir`、`--secret-key`、`--include-demo` 与 `--dry-run`，自动过滤 `urn:portal:local-demo` 与 `DEMO-*` 演示账号及 `seed` 通知、清洗异常邮箱字面量、拆解 `user_auth_identities`（`local_password` / `oidc` / `msso`）、使用 `TokenCipher` 加密老库 `newapi_token`、合并 `platforms` + `portal_endpoints` + `portal_settings`、原子导出 `portal_news_assets.bytes` 至 Docker Volume 并读回校验 SHA256（含 sha256 重复资产 ID 重映射）、合并 `notification_reads` 至 `notifications.read_at` 并保障多次运行幂等。
  - 实现单后端容器交付资产：`Dockerfile`（`node:22-alpine` 只读通过 Buildx `additional_contexts: frontend_src` 构建原前端 `dist` + `python:3.12-slim` + `uv` 非开发运行时 + 自动去除 `entrypoint.sh` CRLF）、`docker/entrypoint.sh`（支持 `init` 执行 `alembic upgrade head && portal-cli bootstrap`，`portal` 启动统一模块化应用）、`docker-compose.yml`（收拢为单一 `portal` 服务 + `gateway` Nginx + `redis:7-alpine` + 可选 `--profile local-db` `mysql:8.4` + `portal-news-assets` 持久卷）及 `docker/nginx/portal.conf`（`client_max_body_size 20m` 与全路径统一反代至 `portal:8000`）。
  - 编写迁移回归测试 `tests/test_migrate_from_v1.py`，覆盖 `dry-run`、Fernet 加解密、Volume SHA256 落盘、演示数据过滤与幂等重跑。
- **配置/迁移/接口变更**：新增 `scripts/migrate_from_v1.py`、`Dockerfile`、`docker/entrypoint.sh`、`docker/nginx/portal.conf`、`docker-compose.yml`；`docker-compose.yml` 通过 `additional_contexts.frontend_src` 只读引用 `../portal-project/frontend` 而不改动原工程。
- **验证结果**：
  - `uv run ruff check .`：通过（0 errors）。
  - `uv run mypy src scripts`：通过（65 source files，0 issues）。
  - `docker compose --env-file .env.example config` 与 `docker compose --profile local-db --env-file .env.example config`：均退出码 0，编排校验通过。
  - `uv run pytest -v`：24 passed in 19.01s，0 failed / 0 skipped / 0 warnings。
  - `git -C ../portal-project status -sb`：工作树洁净，原工程与前端源码零修改。
- **遗留与下一步**：
  - 全量计划阶段已完成，待部署阶段按 `.env` 填入真实生产秘钥并执行 `alembic upgrade head`、`migrate_from_v1.py`（若迁移老库）与 `docker compose up -d --build` 即可上线。

### `2026-11-26` — 运行时联调：Docker 容器化启动与测试隔离加固
- **完成项**：
  - 修复 `pyproject.toml` 运行时依赖：将 `SQLAlchemy[asyncio]>=2.0.35` 与 `greenlet>=3.1.0` 从 `dev` 组提升至主 `dependencies` 并刷新 `uv.lock`，解决非开发容器镜像执行 `alembic upgrade head` 报 `No module named 'greenlet'` 问题。
  - 加固 `Settings.__init__`：当处于 `PYTEST_CURRENT_TEST` 或 `APP_ENV=test` 时默认忽略磁盘 `.env`，保障部署机存在真实 `.env` 时自动化测试依然隔离可重复。
  - 在本机基于 `../portal-project/.env` 与 `platforms.local.json` 生成独立 `.env`（隔离库 `portal_v2`），执行 `docker compose --profile local-db up -d --build` 真实构建 `ai4s-portal-v2:local` 并成功拉起全套容器（`mysql`、`redis`、`init`、`portal`、`gateway`）。
- **验证结果**：
  - `portal-backend-init-1`：在真实 `MySQL 8.4` 完成 `alembic upgrade head`（18 张表）与 `portal-cli bootstrap`（6 平台/系统设置/2 新闻栏目/中心概况/本地管理员）。
  - `docker compose --profile local-db ps`：`gateway`（`127.0.0.1:8806->443/tcp`）、`portal`、`mysql`、`redis` 均显示 `healthy`。
  - 实时 HTTPS 探活（`https://127.0.0.1:8806`）：`/healthz`（200）、`/api/healthz`（200）、`/auth/healthz`（200）、`/sso-assets/auth.css`（200）、`/api/v1/news/context`（200）、`/api/v1/news`（200）、`/api/v1/about`（200）、`/login`（302）、`/v2.html`（302）、`/api/v1/platforms`（401 未登录守卫）全部符合预期。

---

### `2026-11-27` — Step 8：库优先重构（第一批：解析与传输层去手写）
- **完成项**：
  - 新增运行时依赖 `filetype`、`defusedcsv`、`markdown-it-py`；`AGENTS.md` 增加「5. 库优先与选型红线」。
  - `modules/news/service.py`：`summary_for` 改为 `markdown-it-py` AST 提取（跳过代码块与表格）；`detect_image_mime` 改用 `filetype` 识别真实格式，移除手写魔数判断。
  - `integrations/newapi/service.py`：日志 CSV 改用 `defusedcsv.writer`，移除手写公式注入前缀逻辑。
  - `integrations/base.py` + `main.py`：新增进程级共享 `httpx.AsyncClient`（按 `verify` 分池、`SSLContext` 按 CA 路径缓存），由 lifespan 初始化与关闭；未启用共享时保留原「每请求独立客户端」路径供测试使用。
- **配置/迁移/接口变更**：无 HTTP 契约、表结构或环境变量变更；`pyproject.toml` 与 `uv.lock` 新增 3 个依赖。
- **验证结果**：`uv run ruff check .` 通过；`uv run mypy src` 通过（64 source files）；`uv run pytest -q` 24 passed。
- **遗留与下一步**：共享连接池仅在生产 lifespan 生效，需重建镜像后实测；第二批计划用 `redis.asyncio.lock.Lock` 替换手写分布式锁，第三批用 Authlib 替换手写 OIDC 客户端。

### `2026-11-27` — Step 9：分布式锁改用 redis-py 原生 Lock
- **完成项**：`core/redis.py` 的 `distributed_lock` 改用 `redis.asyncio.lock.Lock`（`timeout` / `blocking_timeout` / `thread_local=False` / `raise_on_release_error=False`），移除手写 `SET NX` 轮询、Lua 释放脚本、FakeRedis 兼容分支及 3 个不再使用的导入；dev 依赖调整为 `fakeredis[lua]`（`lupa==2.8`），使测试环境的 `Lock.release()` 可执行 Lua。
- **配置/迁移/接口变更**：无 HTTP 契约、表结构或环境变量变更；`distributed_lock` 的调用签名与「未取到锁返回 `False`」语义保持不变。
- **验证结果**：`uv run ruff check .` 通过；`uv run mypy src` 通过（64 source files）；`uv run pytest -q` 24 passed；容器重建后 `/api/v1/model/overview`、`/api/v1/agents/snapshot`、`/api/aistation/health` 均正常，`portal:lock:*` 无键残留。
- **遗留与下一步**：第三批计划用 Authlib 替换手写 OIDC 客户端，需同步重写 OIDC 测试中的 mock。

### `2026-11-27` — Step 10：复核 OIDC 选型，移除未使用的 Authlib
- **背景**：原计划第三批「用 Authlib 替换手写 OIDC」。查证 `Authlib 1.9.10` 后确认其 `authlib.jose` 与 `authlib.integrations.httpx_client` 均已标记弃用（官方提示改用 `joserfc` 与 `httpx2`），且 `Authlib` 自身依赖 `joserfc>=1.6.8`；改用其 `AsyncOAuth2Client` 会重新引入每实例独立连接池、并需要额外引入 `httpx2`、导致 `tests/test_auth.py` 的 httpx mock 失效，净收益为负。
- **完成项**：`uv remove authlib`（`pyproject.toml` / `uv.lock` 同步）；`docs/01` 技术栈表、`AGENTS.md` 选型清单、`docs/DEVLOG.md` 选型台账、`auth/oidc.py` 模块说明统一改为 `joserfc`。
- **配置/迁移/接口变更**：无 HTTP 契约、表结构或环境变量变更；仅移除一个从未被 import 的依赖。
- **验证结果**：`uv run ruff check .` 通过；`uv run mypy src` 通过；`uv run pytest -q` 24 passed。
- **遗留与下一步**：后续批次转向性能与正确性修复（人员/消息改为 SQL 分页、上游回源 singleflight、`personal/records` 实现）。

### `2026-11-27` — Step 11：人员与消息列表改为 SQL 筛选分页
- **完成项**：
  - `modules/users/service.py`：`list_people` 由「全表加载 + Python 过滤 + 内存切片」改为 SQL 下推——关键字（姓名/工号/邮箱，`%` 与 `_` 已转义）、部门、课题组、角色标签（中文→`role_code`）、状态标签（中文→`active`/`disabled`）均在 SQL 过滤，`ORDER BY id OFFSET/LIMIT` 分页；返回 `{items, page, page_size, total}`；当前页身份记录按 `user_id IN (...)` 批量加载，消除逐行查询。
  - `modules/personal/service.py`：新增 `list_user_messages_page`，类型与已读筛选下推 SQL；`total` 为筛选后总数，`unread` 保持「全部未读数」语义；`/api/v1/messages` 改用该函数。`/api/v1/personal/home` 与 `read-all` 仍使用全量函数，契约未变。
- **配置/迁移/接口变更**：无 HTTP 契约、表结构或环境变量变更；响应字段与分页越界时 `400 分页参数超出范围` 的行为保持一致。
- **验证结果**：`ruff` 通过；`mypy src` 通过（64 files）；`pytest -q` 24 passed；直连生产 MySQL 验证角色/状态/关键字/转义/分页 6 个场景全部正确；容器重建后线上接口复测通过，日志无异常。
- **遗留与下一步**：`personal/home` 仍返回完整收件箱（按需再加 `limit`）；后续批次为上游回源 singleflight（#3）、无工号降级语义（#5）、`personal/records` 实现（#4）。

### `2026-11-27` — Step 12：上游缓存回源加 singleflight
- **完成项**：`integrations/base.py` 的 `ScopedUpstreamCache.get_or_fetch` 增加按缓存键的分布式锁（`portal:lock:portal:cache:*`，TTL 30s、等待 5s）：未命中时仅一个调用方回源，其余等待后重新读缓存；`?refresh=1` 仅在持锁方删除旧键后重新回源；Redis 不可用时捕获 `RedisError` 降级为直接回源，保证可用性优先。
- **配置/迁移/接口变更**：无 HTTP 契约、表结构或环境变量变更。
- **验证结果**：`ruff` / `mypy`（64 files）/ `pytest` 24 passed 全通过；fakeredis 并发验证 10 个并发请求仅回源 1 次、命中缓存 0 次回源、`refresh=1` 回源 1 次、TTL 过期后回源 1 次；容器重建后 `dashboard/model`、`agents/snapshot`、`research/overview`、`compute/overview` 均 200，无锁键残留与异常日志。
- **遗留与下一步**：线上未直接统计上游调用次数（无计数器），collapse 行为以并发用例为准；下一批处理无工号时科研/数据的降级语义（#5），随后实现 `personal/records`（#4）。

### `2026-11-27` — Step 13：修正科研/数据集成范围参数与无工号降级语义
- **背景**：实测上游契约后发现 portal 从未向 `/integration/v1/*` 传 `user` 或 `scope=platform`，导致 `research/literature`、`data/statistics`、`data/activities`、`data/datasets` 一律返回 `400 USER_REQUIRED`，科研与数据分区对**所有账号**都是空数据，且错误被包装成「暂未连通」。
- **完成项**：
  - `integrations/research_data/service.py`：新增 `_integration_scope_params` / `_missing_employee_no`；`fetch_research_overview`、`fetch_data_statistics`、`fetch_data_catalog` 支持 `scope=platform` 时传 `scope=platform`、本人范围传 `user=院工号`；无工号且非平台范围时返回 `state="missing_employee_no"` 与明确文案，不再冒充上游故障；抽出 `_empty_data_statistics_payload` 消除重复结构；`_empty_research_payload` 支持 `missing_field`/`scope` 参数。
  - `integrations/research_data/router.py`：`/api/v1/research/overview`、`/api/v1/dashboard/research`、`/api/v1/data/statistics` 接收并透传 `scope`，注入当前用户。
- **配置/迁移/接口变更**：无表结构与环境变量变更；响应结构不变，仅 `state` 新增 `missing_employee_no` 取值、`_meta.scope` 按实际范围回显 `platform`。
- **验证结果**：`ruff` / `mypy`（64 files）/ `pytest` 24 passed；真实上游直连验证——`research` 平台范围返回 `literature=8/compiled=4`、`data` 平台范围 `daily=7/events=50`、`catalog` 20 条；无工号返回 `missing_employee_no`；容器重建后线上接口 `dashboard/research`、`data/statistics`、`data/catalog` 均为 `ready` 真实数据。
- **遗留与下一步**：`data/catalog` 的 `total` 仍为上游首批条数（未透传分页）；下一批实现 `personal/records`，其本人范围依赖真实院工号，验证需一个可用的 SSO 账号。

### `2026-11-27` — Step 14：个人办理记录接入科研/数据上游任务
- **背景**：`/api/v1/personal/records` 此前恒返回空数组，`/personal/home` 的 `records` 也是硬编码空列表；旧后端从本地 `records` 表读取，新库按设计不保留该表，需改由上游任务接口供给。
- **完成项**：
  - `integrations/research_data/service.py`：新增 `fetch_personal_records`，并行读取 `/integration/v1/research/tasks` 与 `/integration/v1/data/tasks`，按 `task_id/title/capability|type/status/first_succeeded_at/updated_at/has_result/processed_items` 映射为旧契约记录结构（`id/name/platform/kind/state/updated/result/units/owner`），合并后按更新时间倒序；单源失败记为 `partial`，双源均未配置为 `not_connected`；无工号返回 `missing_employee_no`。
  - 新增 `_cst_minute` 统一上游 ISO 时间为 `YYYY-MM-DD HH:MM`，`TASK_KINDS` 补充 `parse/annotation/generation` 中文标签。
  - `modules/personal/router.py`：`/api/v1/personal/records` 返回真实记录并支持 `page/page_size/scope`，`summary` 按全量统计；`/personal/home` 的 `records` 与 `summary` 改为真实数据，新增 `state` 字段。
- **配置/迁移/接口变更**：无表结构与环境变量变更；`/personal/records` 响应新增 `state`/`scope`/`message` 三个附加字段，`/personal/home` 新增 `state`，均为增量、不破坏既有字段。
- **验证结果**：`ruff` / `mypy`（64 files）/ `pytest` 24 passed；真实上游直连返回 104 条记录（research 4 + data 100，`summary.results=53`），字段与时间格式正确；容器重建后线上 `/personal/records?scope=platform` total=104、`/personal/home` records=104，无工号返回 `missing_employee_no`，日志无异常。
- **遗留与下一步**：单源 `limit=100` 为上游批量上限，超过部分未续页；`data` 任务中未收录的 `type`（如 `clean`）仍显示原始英文，与旧后端行为一致。

### `2026-11-27` — Step 15：按平台拆分科研/数据集成，修复资源生命周期与契约一致性
- **结构调整**：`integrations/research_data/` 拆分并删除，改为 `integrations/research/`（科研助手）与 `integrations/datahub/`（数据加工）两个独立包，各自拥有 `service.py` 与 `router.py`；公共能力下沉 `integrations/base.py`（`fetch_integration_json`、`fetch_integration_pages`、`scope_query`、`needs_employee_no`、`format_upstream_minute`、`IntegrationUnavailableError`）；个人办理记录的跨平台聚合上移到 `modules/personal/service.py`，由模块组合集成层，集成层之间不再互相引用。
- **完成项**：
  - `main.py` 分别挂载 `research_router` 与 `data_router`，路由路径与响应结构不变。
  - 列表完整性：`data/catalog` 与个人办理记录改为按上游 `next_cursor` 续页（含页数上限与 `truncated` 标记），`catalog.total` 由 20 提升为真实 60、个人记录由 104 提升为 204。
  - 契约一致性：`frontend-bootstrap` 的 `identity.id` 强制等于 `session.person.id`。
  - 资源生命周期：新增 `DELETE /api/v1/admin/news/assets/{asset_id}`，被文章封面引用返回 `409`，删除时同步清理 Volume 文件并写审计。
  - `Dockerfile` 移除 `COPY ... README.md*` 的通配符依赖。
  - 文档同步：`docs/01` 目录树与运行时版本（3.12-slim）、`docs/03` 执行链路与限流范围、新闻素材删除、科研/数据范围参数与分页说明。
- **刻意不做**（避免把旧工程问题带进新后端）：
  1. 不补 `/demo-assets/*` 兼容路由——该路径只服务旧静态壳，Vue 产物已统一走 `/frontend-assets/*`，`tests/http/02-…/05-页面资源.http` 中对应条目视为过时。
  2. 不内置 `model-api` 假文档——文档库为空属数据缺口，应由管理员在后台创建或从真实老库迁移，不用伪造内容充数。
  3. 不关闭 AIStation TLS 校验——自签证书问题通过 `AISTATION_CA_FILE` 配置解决，不降安全基线。
- **验证结果**：`ruff` 通过；`mypy` 通过（67 source files）；`pytest -q` 24 passed；容器重建后 `research`/`data` 平台范围均 `ready`（文献 8/编译 4、日统计 7/动态 50），`catalog.total=60`、个人记录 `204`、`identity.id` 与 `person.id` 一致；素材删除接口 `409→200→404` 三种路径实测正确。
- **遗留与下一步**：请求体仍是 `dict[str, Any]` 直传，缺 Pydantic 模型（下一批按模块补，需同步对齐错误码）；AIStation 需运维提供 CA 文件；文档库与个人素材的既有测试数据待清理。

### `2026-11-27` — Step 16：写接口请求体改用 Pydantic 模型
- **完成项**：
  - 新增 7 个 `schemas.py`：`modules/news`（文章/栏目/图片/状态）、`modules/users`（人员）、`modules/config`（系统配置）、`modules/about`（概况）、`modules/documents`（单篇/整库导入）、`modules/personal`（批量已读）、`integrations/newapi`（令牌/密钥）。
  - 16 处 `payload: dict[str, Any] = Body(...)` 全部替换为带类型的模型；栏目局部更新使用 `model_dump(exclude_unset=True)` 保持「未传即不改」，布尔与数字字段保留对 `"1"/"0"/"true"/"false"` 与数字字符串的兼容。
  - `core/responses.py` 的校验错误改为定位到具体字段（`请求参数不合法：title: Field required`）；按评审意见删除英文→中文映射表，避免绑定 Pydantic 版本文案。
- **配置/迁移/接口变更**：无表结构与环境变量变更。**缺失必填字段的状态码由 400 改为 422**（与 `docs/03` §1.1 既有约定一致），业务校验仍是 400/409，成功响应结构不变。
- **验证结果**：`ruff` 通过；`mypy` 通过（74 source files）；`pytest -q` 24 passed；容器重建后实测缺 `title` 返回 `422 INVALID_PARAMETERS` 且信息含字段名，创建/删除文章正常，栏目局部更新语义不变。
- **遗留与下一步**：响应体仍由 `core/responses.py` 统一构造为 dict 封套，未引入响应模型（当前无强需求，避免过度建模）。

### `2026-11-27` — Step 17：邮箱校验改用 `email-validator`
- **完成项**：`modules/users/service.py` 删除手写正则 `EMAIL_RE`，改调 `email_validator.validate_email(..., check_deliverability=False)`；失败仍是 `422 邮箱格式不正确。`，行为与文案不变（`email-validator` 本就在依赖列表中，此前声明未用）。
- **未采纳并回退**：曾尝试用 `limits` 公共 API 替换 `slowapi` 以规避对 `limiter._storage` 的私有属性赋值，实际代码比原 7 行配置更长、可读性更差。按「能用成熟封装就用成熟封装」的原则回退为 `slowapi` 装饰器方案（`@limiter.limit("30/minute")`），依赖与文档同步回滚。
- **配置/迁移/接口变更**：无。
- **验证结果**：`ruff` 通过；`mypy` 通过（74 source files）；`pytest -q` 24 passed；重建后非法邮箱返回 `422`，登录限流与防爆破行为不变。

### `2026-11-27` — Step 18：自审「重复造轮子」并收敛重复实现
- **背景**：按「能用现成封装就用」逐行复核本会话改动，发现 4 处手写实现属于重复劳动或与库能力重叠。
- **完成项**：
  1. `modules/users/service.py`：删除手写 `_like_pattern`（转义 `%`/`_`/`\`）与 `.ilike(..., escape="\\")`，改用 SQLAlchemy 自带 `Column.icontains(keyword, autoescape=True)`（内部即 `lower(col) LIKE ... ESCAPE`）。
  2. `integrations/research/` 与 `integrations/datahub/` 各自重复定义的 `_day`、`_scope_meta`、`TASK_DONE_STATES` 与「已完成/待处理」判定，上收 `integrations/base.py` 为 `upstream_day`、`scope_label`、`TASK_DONE_STATES`、`task_state`。
  3. `modules/news/schemas.py`：删除手写布尔真值表 `_as_flag`，布尔与整数字符串转换交还 Pydantic 宽松模式，仅保留「前端空串」这一种归一。
  4. `modules/news/service.py`：删除与模型重复的 `pinned`/`cover_asset_id`/`sort_order`/`is_visible` 手写类型解析（模型已保证类型），栏目局部更新仍用 `exclude_unset` 判断「未传」。
- **配置/迁移/接口变更**：无。非法布尔/数字字符串现在统一走 Pydantic 的 `422`，不再由 service 抛 `400`。
- **验证结果**：`ruff` 通过；`mypy` 通过（74 source files）；`pytest -q` 24 passed；真实 MySQL 验证关键字 `管理` 命中、`%`/`_` 仍被转义（0 结果）；线上验证 `pinned:""`→0、`pinned:"true"`→1，栏目只传 `is_visible` 时名称保留、`sort_order:"3"` 正确转 3；测试文章与栏目排序已复原。
- **复核后确认保留手写**（无合适库或库只覆盖一半）：统一响应封套与 `ETag`/`If-Match` 语义、`Origin`/`Referer` 白名单、院网私有 SSO 与老库 ETL、`gmssl` 薄封装。

### `2026-11-27` — Step 19：清理 schema 里的空转封装
- **完成项**：`modules/news/schemas.py` 删除 `_empty_to` 与 `_blank_to_none`（后者只是 `_empty_to(value, None)` 的一层空转），改用 Pydantic 自带的 `BeforeValidator` 声明为 `BlankNone` / `BlankFalse` 两个类型别名，直接内联在字段注解上；文件由 78 行降到 54 行。
- **配置/迁移/接口变更**：无。空串归一语义不变：`pinned:""`→0、`pinned:"true"`→1、`cover_asset_id:""`→null、`sort_order:""`→null。
- **验证结果**：`ruff` 通过；`mypy` 通过（74 source files）；`pytest -q` 24 passed；重建后实测上述四种归一与原文一致，测试文章已清空（`news_articles=0`）。

### `2026-11-27` — Step 20：消除新增的重复实现，并把反模式写进项目规则
- **背景**：按 AST 扫描全仓（空转封装 / 重复函数 / 手写真值表 / 手写 LIKE 转义）复核本会话产出，发现拆分集成时把 `_requested_days` 复制成了三份。
- **完成项**：
  - `integrations/base.py` 新增 `requested_days`，`newapi` / `research` / `datahub` 三个路由删除本地副本改为共用。
  - `integrations/newapi/service.py` 删除只做转发的闭包 `_cnt`，三处调用直接展开为 `_sec_data(key).get("total")`。
  - `AGENTS.md` §5 重写为「库优先与反模式红线」：新增「不要拆掉现成封装」「禁止空转封装」「禁止手写库已有转换」「禁止重复实现工具函数」「禁止重复校验」五条，并附交付前五问自查清单；把本次踩过的 `_blank_to_none`、`_as_flag`、`limits` 返工都作为反例写入口径。
- **复核后判定保留**（非反模式）：`newapi` 的 `site`/`calls` 与 `main.py` 的 `refresh` 各有一处成员判断，值来自 `dict`/`QueryParams` 而非模型，抽 helper 反而增加间接层，故保留并在此记录。
- **验证结果**：`ruff` 通过；`mypy` 通过（74 source files）；`pytest -q` 24 passed；容器重建后 `days=15` 在三个看板接口仍返回 `400`，`days=30` 与 `/dashboard/model` 正常。

### `2026-11-27` — Step 21：全仓反模式复扫（跨模块重复、错位工具函数）
- **背景**：按 AST 扫描整个 `src/portal`（空转封装、跨模块重复函数体、重复常量、私有属性、服务层残留 `isinstance`、路由重复注册），不限于本次改动文件。
- **扫描结论**：空转封装 0、重复常量 0、服务层残留类型判断 0、路由重复注册 0、私有属性仅 `core/limiter.py` 3 处（slowapi 存储切换，已按 §5.2 记录为既定例外）。
- **完成项**：
  1. `news/router.py` 与 `about/router.py` 的 `*_context` 处理器逻辑完全相同 → 新增 `auth.session.public_context(auth)`，两处各剩一行。
  2. `about/router.py` 反向依赖 `news.router` 的 `PUBLIC_META`/`SHORT_CACHE` → 常量上收 `core/responses.py`，解除路由间互相引用。
  3. `news/service.py` 的 `stamp_beijing` 与 `core/db.format_cst_date(..., with_time=True)` 实现重复（仅空值不同）→ 删除前者，`format_cst_date` 增加 `empty` 参数，news/about 统一调用。
- **核实后保留**：`dify` 分页 `while True`（有 100 页上限与“分页未前进”检测）、`aistation.parse_sort_epoch` 多格式时间解析、`news`/`documents` 的业务标识正则、`web`/`about` 对 `news`/`config` 服务层的正常组合调用。
- **验证结果**：`ruff` 通过；`mypy` 通过（74 source files）；`pytest -q` 24 passed；重建后 `news/context`、`about/context` 在未登录与管理员两种状态返回一致，`about.updated_at` 仍为东八区 `YYYY-MM-DD HH:MM`。

### `2026-11-27` — Step 22：锁定 slowapi 版本
- **背景**：`core/limiter.py` 通过 `limiter._storage_uri` / `_storage` / `_limiter` 切换存储后端，属库私有属性；slowapi 升级若改名不会报错，只会静默退回内存存储，导致多 Worker 下限流失效。
- **完成项**：`pyproject.toml` 依赖由 `slowapi>=0.1.10` 收紧为 `slowapi==0.1.10`，`uv.lock` 同步；升级时须先复核 `limiter` 的存储属性命名。
- **配置/迁移/接口变更**：无。
- **验证结果**：`ruff` 通过；`mypy` 通过（74 source files）；`pytest -q` 24 passed（含登录 429 用例）。

### `2026-11-27` — Step 23：配置去 IP 化，内部服务改用域名
- **背景**：排查算力页「横杠」时确认 AIStation 是自签证书、`AISTATION_API_BASE` 为裸 IP，请求在 TLS 握手即失败。用户要求「URL 有域名的就用域名」。
- **探活结论**（容器内实测）：`aist.ai.izaas.cn` 上 `/api/idam/v1/security/secret` 返回 200（登录接口走域名可用），但 `/iresource/v1/*`、`/imonitor/v1/*` 均为 nginx `404 text/html`（域名不代理北向接口）；`msso-bridge.izaas.cn/authorize` 返回 400 登录失败页、`/dify/session` 返回 `403 {"error":"forbidden"}`，路径均存在。
- **完成项**：
  - `.env`：`AISTATION_BASE`、`AISTATION_PORTAL_BASE` 由 `https://192.168.201.2:32206` 改为 `https://aist.ai.izaas.cn`；`BRIDGE_AUTHORIZE`、`DIFY_SESSION_ENDPOINT` 由 `http://192.168.200.136:8801/*` 改为 `https://msso-bridge.izaas.cn/*`；`NEWAPI_ADMIN_LOGIN_URL` 由 `http://192.168.200.136:3001/sign-in` 改为 `https://llm.ai.izaas.cn/sign-in`。
  - `core/config.py`：同步 `oidc_issuer`、`bridge_authorize`、`dify_session_endpoint` 三个默认值，避免缺键时退回 IP。
  - `.env.example`：同步上述三项（`OIDC_ISSUER`、`BRIDGE_AUTHORIZE`、`DIFY_SESSION_ENDPOINT`）。
  - 保留 `AISTATION_API_BASE=https://192.168.201.2:32002`：域名不代理北向接口，改域名会 404。
- **配置/迁移/接口变更**：仅环境变量取值与默认值，无表结构、HTTP 契约变更。
- **验证结果**：`ruff` 通过；`mypy` 通过（74 source files）；`pytest -q` 24 passed；容器按新 `.env` 重建后 `docker exec … printenv` 确认七项取值已生效，4 个容器 healthy。
- **遗留与下一步**：本次只解决了 AIStation **登录侧**证书（域名证书受信）；数据侧 `32002` 仍是自签证书，`/iresource/*`、`/imonitor/*` 依旧 `CERTIFICATE_VERIFY_FAILED`，算力页指标仍为 `null`（前端显示「—」）。仍需二选一：取 CA 配 `AISTATION_CA_FILE`，或经确认后设 `AISTATION_TLS_VERIFY=false`。原后端 `src/demo_backend/aistation.py:63-65` 是直接 `CERT_NONE` 跳过校验，可作对照。

### `2026-11-27` — Step 24：关闭 AIStation TLS 校验并实测取数
- **背景**：Step 23 后数据侧 `32002` 仍为自签证书，`/iresource/*` 全部 `CERTIFICATE_VERIFY_FAILED`，算力页指标为 `null`。经用户明确同意，关闭该校验（与 `AGENTS.md` 原「不关闭 AIStation TLS 校验」口径冲突，以本次确认为准，取到 CA 后应改回）。
- **完成项**：`.env` 新增 `AISTATION_TLS_VERIFY=false`；容器按新环境变量重建。
- **验证结果**：容器内用应用自身 `AsyncAIStationClient` 实测（非旁路脚本）——`tls_verify=False`、`verify resolved to=False`；`get_token()` 登录成功（token 36 字节）；`/iresource/v1/train/job-statistic-info` 返回真实数据 `{unTerminatedNum:0, running:0, pending:0, homePageRunning:0, cpuNum:0, acceleratorCardNum:0}`。即平台当前确实无运行/排队训练任务，页面应显示 `0` 而非「—」。
- **发现（未处理，待确认）**：`platforms` 表中 `compute.base_url` 仍为 `https://192.168.201.2:32206`，`resolve_runtime_endpoints` 用 DB 值覆盖 `.env`，因此 Step 23 改的 `AISTATION_PORTAL_BASE` 对运行时不生效；`AISTATION_SSO_ENTRY` 同为该 IP，且 `_validate_start_entry` 要求入口与 base 同源，两者必须成对修改。
- **遗留与下一步**：取得 CA 后回滚为 `AISTATION_TLS_VERIFY=true` + `AISTATION_CA_FILE`；待确认是否把 DB `platforms.compute.base_url` 与 `AISTATION_SSO_ENTRY` 一并改为域名 `https://aist.ai.izaas.cn`。

### `2026-11-27` — Step 25：算力平台运行时基址去 IP（DB + 环境变量成对修改）
- **背景**：Step 23 只改了 `.env`，但 `resolve_runtime_endpoints` 优先取 `platforms` 表，`compute.base_url` 仍是 `https://192.168.201.2:32206`，域名改动在运行时未生效。
- **完成项**：
  - `platforms` 表 `code='compute'` 的 `base_url` 由 `https://192.168.201.2:32206` 改为 `https://aist.ai.izaas.cn`（`entry_url` 为 NULL 未动，`row_version` 未改）。
  - `.env` 的 `AISTATION_SSO_ENTRY` 同步改为 `https://aist.ai.izaas.cn/api/idam/v1/sso/login`——`_validate_start_entry`（`auth/sso_platforms.py:93`）要求入口与 base 同源，两者必须成对修改。
  - 删除 Redis `portal:config:snapshot`（键本已不存在，返回 0），避免 5 分钟内平台卡片仍显示旧 IP。
- **验证结果**：DB 查询确认 `compute.base_url=https://aist.ai.izaas.cn`；容器重建后 `printenv` 五项 AIStation 变量符合预期；容器内用应用自身客户端以域名基址实测——登录成功（token 36 字节），`/iresource/v1/train/job-statistic-info` 返回真实数据（五项均为 0）。
- **遗留与下一步**：`AISTATION_TLS_VERIFY=false` 仍在（数据侧 `32002` 自签），取得 CA 后改回 `true` + `AISTATION_CA_FILE`；`AISTATION_API_BASE` 维持 `https://192.168.201.2:32002`（域名不代理北向接口）。

### `2026-11-27` — Step 26：新增独立 `DOCS_ENABLED` 开关
- **背景**：`APP_ENV=prod` 时 `docs_url`/`redoc_url`/`openapi_url` 被硬编码关闭，排障时无法查看接口文档；直接切 `APP_ENV=dev` 会连带关闭 prod 的强密钥守卫。
- **完成项**：`core/config.py` 新增 `docs_enabled: bool = False`；`main.py` 改为 `docs_on = not cfg.is_prod or cfg.docs_enabled` 统一决定三个路由；`.env.example` 补充 `DOCS_ENABLED=false` 与说明；本机 `.env` 置 `true`。
- **配置/迁移/接口变更**：新增环境变量 `DOCS_ENABLED`（默认 `false`，`dev`/`test` 行为不变）。**`/docs`、`/redoc`、`/openapi.json` 无鉴权**，开启即暴露全部路由与 schema，生产需显式开启并自行评估暴露风险。
- **验证结果**：`ruff` 通过；`mypy src` 通过（74 source files）；`pytest -q` 24 passed；重建后 `https://127.0.0.1:8806/docs`、`/redoc`、`/openapi.json`、`/healthz` 均 200；容器内构造两种配置核对路由表——`prod + false` 为 `[]`，`prod + true` 为四个文档路由，无需反复重建验证。

### `2026-11-27` — Step 27：安全审计与代码质量评估缺陷集中整改
- **背景**：对照 `2026-11-25` 前后端审计与 `2026-11-27` 评估报告逐项复核，按主人确认口径落地修复并全面复用现有框架/标准库：
  - `S03 / F30` 非管理员禁传 `scope=platform` 返回 `403`，`super_admin` 缺省按 `platform` 查全站；
  - `S12` Dify 工作区保持共享开放（不额外收紧）；
  - `S09` 未发布/未绑定新闻图片仅管理员可预览，删除同时校验正文 Markdown 引用；
  - `F15` AIStation 部门维度诚实降级返回 `missing_fields=["department_mapping"]`；
  - 不引入 `F01` 最早期老表与 `F17` 历史模式，严格只读保留 `../portal-project`。
- **完成项**：
  1. `edf83af` **权限隔离与 401 防护**：`integrations/base.py` 新增 `resolve_integration_scope` 收敛科研/数据/个人办理记录的角色范围校验；`modules/personal/service.py` 接入 `research_tasks` 并为 `super_admin` 如实输出 `newapi.scope="platform"`；`integrations/newapi/service.py` 抽取 `_raise_mapped_personal_error`，使 `list_model_keys` 遇 `401` 降级、`export_model_logs_csv` 将 `401` 映射 `403`，彻底消除上游 `401` 透传登出风险。
  2. `b94d311` **ETL 主键防撞与外键重映射**：`scripts/migrate_from_v1.py` 改由不可变业务身份（`employee_no`、本地 `auth_email`、`issuer+subject`、栏目/部门 `code`、`sha256`）匹配目标行，空闲主键才沿用源 `id` 否则自增分配，并全程通过 `user_id_map` 转换文章、概况、手册、收藏、通知与审计日志的外键。
  3. `17112b8` **AIStation 与 Datahub 补全**：`aistation/client.py` 用 Python 3.11+ `datetime.fromisoformat()` 修复 `parse_sort_epoch` 对 UTC `'Z'` 的 8 小时偏差并暴露 `fetch_all_pages` 截断标记；`aistation/service.py` 移除推理服务可变显示名 `user.name` 匹配、`job_detail` 按 `(id, kind)` 精确筛选、驾驶舱与概览纳入手工单源失败与截断至 `missing`、`rankings?scope=department` 诚实降级；`datahub/service.py` 在未加本地过滤且分页截断时保留上游 `total`。
  4. `8a45b97` **Dify 容错、新闻资产防护与构建卫生**：`dify/service.py` 透传 `conversations`/`workflow_runs` 子接口错误并使快照异常时 `model_ready=False`；`modules/news` 注入既有 `OptionalAuth` 限制未发布素材公开读取（管理员预览附 `private, no-store`），并用 `markdown-it-py` + `HTMLParser` + `urlsplit` 抽取正文资产引用拦截 `delete_asset`；`.dockerignore` 排除 `.portal-session*`。
- **配置/迁移/接口变更**：同步更新 [02-数据库设计与迁移方案.md](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/docs/02-数据库设计与迁移方案.md) ETL 规则表与 [03-接口契约与模块详细设计.md](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/docs/03-接口契约与模块详细设计.md) 接口语义（未改表结构与环境变量）。
- **验证结果**：`uv run ruff check .` 通过；`uv run mypy src scripts/migrate_from_v1.py` 通过（75 source files）；`uv run pytest -v` **28 passed in 30.66s**（含 `S03`/`S04`/`S05`/`S09`/`F05`/`F07`/`F08`/`F10`/`F11`/`F13`/`F15`/`F19`/`F29` 新增回归断言）；确认 `../portal-project` 工作树干净未改动。
- **遗留与下一步**：`S02` 需运维提供 AIStation 自签证书 CA 后配置 `AISTATION_CA_FILE` 并恢复 `AISTATION_TLS_VERIFY=true`；原 `../portal-project` 前端表现与外置 OIDC 桥问题不在本后端修改范围内。

### `2026-11-28` — Step 28：响应代码复核补齐 5 类边界缺陷与稳健性加固
- **背景**：对照 `2026-11-27-近期缺陷修复代码复核.md` 逐项核实后，在遵守「不重复造轮子 + `../portal-project` 只读」边界的前提下完成第二轮补修。
- **完成项**：
  1. `0d5bb8f` **新闻图片公开判定与可撤回短缓存（`S09`）**：`modules/news/service.py` 抽共用条件 `_public_article_clauses` 对齐正文 4 条件（`published` + 非空且已到 `published_at` + 栏目可见），防止定时新闻/隐藏栏目图片提前泄露；`modules/news/router.py` 将公开素材缓存改用既有 `SHORT_CACHE`（`public, max-age=60` 配合 `ETag/304`），管理员预览维持 `private, no-store`。
  2. `cd71831` **算力推理归属优先与 `admin_get` 401 防护（`S05` / `F05`）**：`aistation/service.py` 对带 `userId` 的推理服务严格以 `str(userId) == str(ai_uid)` 判定，禁止同名/同工号文本越过不匹配的 `userId`；非超管返回 `owner` 缺失或别名时兜底为 `emp`，兼容前端 `ComputePage.vue` 二次过滤。`newapi/service.py` 的 `admin_get` 对静态令牌或刷新后仍返回 `401` 统一转抛 `503`。
  3. `191fc56` **ETL 四项加固（`S04`）**：`scripts/migrate_from_v1.py` 写库前拒绝缺少工号/本地账号/SSO 三项标识的老用户（防重跑自增复制）；全量核验多业务身份指向一致性与同类型既有身份冲突并中止；`audit_logs` 去重覆盖 `actor/object/result` 全维度防同请求同秒丢日志；正文素材重映射改用单遍 `re.sub` 正则 `_ASSET_LINK_RE` 消除 `/assets/1` 误伤 `/assets/10` 与链式二次替换。
  4. `a4d5d8f` **个人任务归属、截断标记与目录上限**：`research/service.py` 与 `datahub/service.py` 的 `fetch_tasks` 在 `scope="platform"` 下优先使用源端归属而非超管 ID，并返回 `(records, truncated)` 经 `personal/service.py` 与 `personal/router.py` 透出 `truncated`；`data/catalog` 上限由 5 页扩至 20 页（2000 条）。`personal_overview_payload` 为遵守单 `AsyncSession` 并发安全维持顺序调用并同步更正文档描述。
- **配置/迁移/接口变更**：同步更新 [03-接口契约与模块详细设计.md](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/docs/03-接口契约与模块详细设计.md) 新闻缓存/公开条件、个人中心顺序聚合、`truncated` 与目录上限口径（无表结构与环境变量变更）。
- **验证结果**：`uv run ruff check .` 通过；`uv run mypy src scripts/migrate_from_v1.py` 通过（75 source files）；`uv run pytest -v` **29 passed in 30.54s**（含定时/隐藏栏目图片、推理 `userId` 冲突与 `owner` 兜底、`admin_get` `503`、ETL 弱/冲突身份中止、同请求审计与正则重映射新增断言）；`../portal-project` 工作树干净未改动。
- **遗留与下一步**：`S02` 仍待运维提供 AIStation 自签 CA 后配置 `AISTATION_CA_FILE`；`../portal-project` 前端表现与外置 OIDC 桥保持只读不动。

### `2026-11-28` — Step 29：复盘回调误改项并补齐科研/数据加工 11-27 真实联调口径
- **背景**：对照旧后端 `demo_backend`、现有 Vue 源码及 11-27 真实联调契约复盘前两轮审评与 git 提交，发现“个人中心误升 `platform` 触发 Datahub 422”、“推理服务去兜底与现有 `ComputePage.vue` 冲突”、“ETL 弱标识未校密码哈希”，以及新后端尚未同步科研/数据加工 11-27 联调补丁等问题，在不引入冗余抽象的前提下完成回调与补齐。
- **完成项**：
  1. **个人中心回调 `self` 口径与 `base.py` 公共能力整理**：`integrations/base.py` 抽取共用 `cst_date_window`、校验 `resolve_integration_scope` 合法枚举（非法 `400`），并为 `fetch_integration_json` / `fetch_integration_pages` 扩展 `extra_headers`；`modules/personal/service.py`、`research/service.py` 与 `datahub/service.py` 的 `fetch_tasks` 恢复个人中心 `/personal/home`、`/personal/records`、`/personal/overview`（科研块）严格走 `scope=self` + `user=<工号>`（科研任务附带 `X-On-Behalf-Of` 请求头），管理员传 `scope=platform` 明确报 `400`（非管理员仍 `403`），避免超管无工号打到上游 422；`dify.scope` 如实标注 `authorized`，`actual_scope` 维持 `self`。
  2. **AIStation 推理 `owner` 兼容与 ETL 密码哈希校验**：`aistation/service.py` 在 `userId` 严格鉴真通过后，若上游文本字段不匹配前端 `[emp, user.name, id]` 过滤则兜底填 `emp`；`scripts/migrate_from_v1.py` 补全 `has_local` 同时校验 `auth_email` 与 `hashed_password` 非空。
  3. **同步科研助手 & 数据加工 11-27 联调口径**：`research/service.py` 补充 `/statistics` 的 `from/to` 窗口参数与早接入区间回溯、`_daily_increments` 相邻差分还原日增量、`coverage_from` 前置断线（`None`）、`literature` 游标分页与 `/knowledge-pages` 并行读取（缺失温和降级记入 `missing_fields`）；`datahub/service.py` 补充 `from/to`、`coverage_from` 前置断线、`activities` 多页游标翻页（上限 2000 条）与非 `platform` 目录 `status=published`。
- **配置/迁移/接口变更**：同步更新 [03-接口契约与模块详细设计.md](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/docs/03-接口契约与模块详细设计.md) 个人中心、AIStation 与科研/数据接口口径（无表结构与环境变量变更）。
- **验证结果**：`uv run ruff check .` 通过；`uv run mypy src scripts/migrate_from_v1.py` 通过（75 source files）；`uv run pytest -v` **29 passed in 41.78s**；`../portal-project` 工作树干净未改动。
- **遗留与下一步**：`S02` 仍待运维提供 AIStation 自签 CA 后配置 `AISTATION_CA_FILE`；`../portal-project` 保持只读。

### `2026-11-28` — Step 30：新增 `README.md`
- **完成项**：新增项目根目录 [README.md](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/README.md)，按实际代码与配置整理项目结构、Docker Compose（内置 MySQL `--profile local-db` 与外部 MySQL）部署步骤、本地 `uv` 开发与检查命令、`scripts/migrate_from_v1.py` V1 迁移用法及权威设计文档索引。
- **配置/迁移/接口变更**：无代码、表结构或接口变更。
- **验证结果**：核对所有目录路径、环境变量、CLI 参数及命令与源码/配置一致；工作树仅新增 `README.md` 与 `DEVLOG.md` 更新，`../portal-project` 严格只读干净。
- **遗留与下一步**：无。

### `2026-11-28` — Step 31：按写作规范润色 `README.md`
- **完成项**：按照最新写作与文档规范重写 [README.md](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/README.md)，清理缩写词、多事项混写长句和多余括号，将环境变量与迁移参数补充说明移至表格外部，并删除表格单元格末尾标点与中文双引号。
- **配置/迁移/接口变更**：无代码、表结构或接口变更。
- **验证结果**：核对全文（共 161 行）不存在中文双引号 `U+201C` / `U+201D`、`不是……而是……` 句式及表格句末标点，5 处文档索引链接目标全部存在，`../portal-project` 保持只读未改动。
- **遗留与下一步**：无。

### `2026-11-29` — Step 32：`auth`、`core`、`db` 与 `integrations` 已有轮子复用改造
- **完成项**：
  1. [auth/oidc.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/auth/oidc.py) 的 `verify_id_token` 改用 `joserfc.jwt.JWTClaimsRegistry` 原生校验 `iss`、`aud` 与 `nonce`；[auth/sso_platforms.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/auth/sso_platforms.py) 复用 `core.config.normalize_origin` 替代手写同源比对；[auth/service.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/auth/service.py) 的 `load_user_bundle` 改用单条 `outerjoin` 配合 `selectinload(User.identities)`；[auth/router.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/auth/router.py) 的 `admin_login_post` 改用 FastAPI `Form`/`Cookie` 绑定与 Redis `expire(..., nx=True)`。
  2. [core/config.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/core/config.py) 的 `async_database_url` 改用 `sqlalchemy.engine.URL.create`；[core/security.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/core/security.py) 复用 `core.config.normalize_origin`；[core/redis.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/core/redis.py) 的 `record_upstream_failure` 改用 `expire(..., nx=True)`；[db/base.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/db/base.py) 移除全仓无引用的 `ci_varchar`。
  3. [newapi/service.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/integrations/newapi/service.py) 的 `_extract_session_cookie` 改用标准库 `http.cookies.SimpleCookie`；[dify/service.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/integrations/dify/service.py) 改用 `httpx.URL.copy_merge_params` 拼参、复用 `normalize_origin` 验源并移除 `_slice_agents_list` 中多余的重复 `parse_page_args` 调用。
  4. [test_auth.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/tests/test_auth.py)、[test_core_and_models.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/tests/test_core_and_models.py)、[test_integrations_newapi.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/tests/test_integrations_newapi.py) 与 [test_integrations_dify_research.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/tests/test_integrations_dify_research.py) 补充对应回归测试。
- **配置/迁移/接口变更**：无表结构、环境变量、Redis 键空间与 HTTP 契约变更；未新增抽象文件，`integrations/base.py` 与 `auth/msso.py` 保持未改动。
- **验证结果**：`uv run ruff check .` 通过；`uv run mypy src` 通过（74 source files）；`uv run pytest -v` 35 passed（耗时 26.51s）；确认 `../portal-project` 与 `aistation` / `datahub` / `research` / 集成路由文件未改动。
- **遗留与下一步**：按需继续按同一严格标准排查 [src/portal/modules](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/modules)。

### `2026-11-29` — Step 33：`modules` 全业务模块已有轮子复用排查与改造
- **完成项**：
  1. [about](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/modules/about/schemas.py) 改用 Pydantic `AboutIn` 校验非空与字符上限；[config](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/modules/config/schemas.py) 改用 `EndpointsIn` / `PortalUrlsIn` 嵌套模型与字段校验器替代 `save_admin_settings` 手写字典及 `validate_http_endpoint`；[documents](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/modules/documents/schemas.py) 改用 `DocumentIn` / `DocumentImportIn` 替代 `validate_document_payload` 与导入循环检查，保留已有文档不可变元信息。
  2. [news/schemas.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/modules/news/schemas.py) 与 [news/service.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/modules/news/service.py) 改用 `NewsArticleIn` / `NewsCategoryIn` 校验、`datetime.fromisoformat` + `CST` 与 `.icontains(q, autoescape=True)`。
  3. [personal/schemas.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/modules/personal/schemas.py) 与 [personal/service.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/modules/personal/service.py) 改用 `ReadAllIn` 校验 ID 列表、`parse_page_args(..., default_size=100, max_size=200)` 与 `.icontains(q, autoescape=True)`。
  4. [users/schemas.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/modules/users/schemas.py) 与 [users/service.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/modules/users/service.py) 改用 `PersonIn`（含 `email-validator` 与模型联动校验）替代 `save_person` 手写校验，并以 `selectinload(User.identities)` 替代 `list_people` 手写二次查询。
  5. 确认 [modules/web](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/modules/web)、[cli.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/cli.py)、[main.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/main.py) 与 [alembic](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/alembic) 无需改造；在 [test_users_config.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/tests/test_users_config.py)、[test_news_about_docs.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/tests/test_news_about_docs.py) 与 [test_personal_web.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/tests/test_personal_web.py) 补充对应回归用例。
- **配置/迁移/接口变更**：无表结构、环境变量、Redis 键空间与响应封套变更；`about` / `documents` / `news` / `users` 原在 service 手写抛 400 的入参格式错误现由 FastAPI + Pydantic 统一按 `RequestValidationError` 返回 422。
- **验证结果**：`uv run ruff check .` 通过；`uv run mypy src` 通过（74 source files）；`uv run pytest -v` 38 passed（耗时 40.35s）；确认 `web` / `cli.py` / `main.py` / `alembic` 与 `../portal-project` 未改动。
- **遗留与下一步**：全仓源码与迁移脚本已逐文件排查完毕。

### `2026-11-29` — Step 34：补充 6 处手搓细节清理与边界对齐
- **完成项**：
  1. [auth/oidc.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/auth/oidc.py) 的 `authorize_url` 改用 `httpx.URL.copy_merge_params` 合并授权参数并删除未使用的 `urlencode`；[auth/service.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/auth/service.py) 与 [modules](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/modules)（`about`、`config`、`documents`、`news`、`users`）共 12 处移除手写 `use_for_update` 方言判断，直接调用 `.with_for_update()`（SQLite 方言下本为空操作）。
  2. [integrations/base.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/integrations/base.py) 的 `format_upstream_minute` 移除多余的 `replace("Z", "+00:00")`，直接交由 Python 3.11+ `datetime.fromisoformat` 解析；`async_http_request` 移除多余包装类 `_TransientUpstreamError`，由 tenacity `retry_if_exception_type` 原生按元组重试并在耗尽后保留原始异常类型。
  3. [integrations/newapi/schemas.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/integrations/newapi/schemas.py) 为 `CredentialIn`、`ModelKeyIn` 增加 `str_strip_whitespace=True` 与 `Field(min_length=1)`，并在 [newapi/service.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/integrations/newapi/service.py) 去掉对应手写空值与类型判断。
  4. [modules/personal/router.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/modules/personal/router.py) 的 `personal_overview` 改用 `integrations/base.py` 已有的 `requested_days` 校验 `days`。
  5. [test_auth.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/tests/test_auth.py)、[test_integrations_newapi.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/tests/test_integrations_newapi.py) 与 [test_personal_web.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/tests/test_personal_web.py) 补充对应回归用例。
- **配置/迁移/接口变更**：无表结构、环境变量、Redis 键空间变化；GET 超时在 `aistation`/`dify` 下由 502 变为与 POST 一致的 504，`personal_overview` 非法 `days` 文案统一为 `requested_days` 文案，`newapi` 空白令牌/密钥名由 Pydantic 返回 422。
- **验证结果**：`uv run ruff check .` 通过；`uv run mypy src` 通过（74 source files）；`uv run pytest -v` 39 passed（耗时 40.30s）；`docs/2026-11-29-手搓实现排查与替换计划.md` 与 `../portal-project` 保持未改动。
- **遗留与下一步**：无。

### `2026-11-29` — Step 35：复用已有密钥校验、摘要、日期与编码实现

- **完成项**
  1. `core/crypto.py` 的 `derive_fernet_key` 保留 44 字节门槛，由 `Fernet(raw)` 一次完成 Base64 解码与密钥长度校验，沿用原 SHA-256 派生分支。
  2. `integrations/base.py` 的 `ScopedUpstreamCache.build_key` 改用现有 `sha256_hex`，沿用原查询串和摘要前 24 位构造缓存键。
  3. `integrations/datahub/service.py` 的 `fetch_statistics` 优先取上游 `as_of`，缺失时用现有 `cst_today_str()` 取得东八区日期。
  4. `auth/oidc.py` 的 `new_pkce` 直接用 `joserfc.util.urlsafe_b64encode` 生成无填充的 challenge 编码，移除仅供此处使用的 `b64url`。
- **验证结果**：已按授权使用项目 uv 环境执行四项本地定向断言，全部通过，退出码为 0。Fernet 覆盖有效密钥、无效的 44 字节输入与普通口令；缓存键覆盖乱序参数与空格编码；Datahub 使用模拟上游，覆盖日期优先与东八区当日回退；PKCE challenge 与从 verifier 独立重算的无填充 Base64URL 结果一致。

### `2026-11-29` — Step 36：技术栈复查，替换手写 URL 参数合并与 days 校验
- **完成项**：
  1. [auth/sso_platforms.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/auth/sso_platforms.py) 的 `_newapi_start_url` 不再用 `urlsplit`/`parse_qsl`/`urlencode`/`urlunsplit` 手动合并授权参数，改为与 `oidc.authorize_url` 相同的 `httpx.URL.copy_merge_params`，并删除多余导入。已实测两种写法输出逐字一致。
  2. [aistation/service.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/integrations/aistation/service.py) 删除 3 处手写的 `days_str not in ("7", "30")`。[aistation/router.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/integrations/aistation/router.py) 与其他集成路由保持一致，改为声明 `days: int` 并调用已有的 `requested_days`。
- **配置/迁移/接口变更**：无表结构、环境变量或 Redis 键变更。AIStation `dashboard/resources`、`dashboard/rankings`、`personal/aistation` 收到非整数 `days` 时，返回码由 400 变为 422；超出 7/30 时仍返回 400，文案统一为 `requested_days` 的文案。
- **验证结果**：`uv run ruff check .` 通过；`uv run mypy src` 通过（74 source files）；`uv run pytest -q` 39 passed（35.87s），覆盖 Step 35 与本轮改动。
- **遗留与下一步**：以下项已排查但未改动，均已记入 `docs/2026-11-29-现有实现复用补查计划.md`，待主人确认后再处理：布尔真值表、`limit` 解析、`read` 筛选、XFF 解析、`_num` 重复。

### `2026-11-30` — Step 37：结构化运行日志全链路埋点与 Docker 内置 Elasticsearch 8.x 接入
- **完成项**：
  1. [core/logging.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/core/logging.py)：升级为 ES 8.x 友好 JSON 格式（`@timestamp`、`service="portal"`、`env`、`request_id`、`ensure_ascii=False`），补齐异常堆栈渲染（`StackInfoRenderer`/`format_exc_info`）、嵌套敏感字段脱敏（`password`/`secret`/`token`/`authorization`/`cookie`/`api_key` 等），收敛 `uvicorn` 日志并压低 `httpx`/`httpcore`/`sqlalchemy.engine` 级别至 `WARNING`；`dev` 自动切换 `ConsoleRenderer`。
  2. [main.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/main.py) 与 [auth/session.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/auth/session.py)：在 `request_scope_middleware` 补齐 HTTP 访问日志（记录 `method`/`path`/`client_ip`/`status_code`/`duration_ms`，`/healthz` 与静态资源 2xx/3xx 降为 `DEBUG`）与启停日志；鉴权通过后绑定 `user_id`/`role` 到 `structlog.contextvars`，会话失效踢出记录 `warning`。
  3. [core/responses.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/core/responses.py)：为全部异常处理器补齐分级日志，并新增未捕获 `Exception` 兜底处理器（记录堆栈并返回统一 500 JSON 封套）。
  4. [integrations/base.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/integrations/base.py)、[auth/router.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/auth/router.py)、[auth/service.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/auth/service.py)、[cli.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/cli.py)：补齐上游请求耗时/慢请求/重试/熔断/缓存降级/子源降级、本地管理员登录与锁定、OIDC/MSSO 异常、工号变更撤凭据及 CLI bootstrap 日志。
  5. [docker-compose.yml](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/docker-compose.yml)、[docker/fluent-bit/fluent-bit.conf](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/docker/fluent-bit/fluent-bit.conf)、[docker/fluent-bit/parsers.conf](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/docker/fluent-bit/parsers.conf) 与 [.env.example](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/.env.example)：为 `portal` 配置 `json-file` 轮转，内置单节点 `elasticsearch:8.17.4`（默认国内源 `docker.1ms.run/elasticsearch:8.17.4`、`-Xms512m -Xmx512m`、`portal-es-data` 卷、仅绑定 `127.0.0.1:9200`）与 `fluent-bit:3.2`（默认国内源 `docker.1ms.run/fluent/fluent-bit:3.2`，仅放行 `service == "portal"`，按天写入 `${ES_INDEX_PREFIX}-YYYY.MM.DD`）。
  6. [tests/test_logging.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/tests/test_logging.py)：新增日志格式、脱敏、访问日志降噪与未捕获 500 兜底单测；同步更新 [docs/01-总体架构与技术方案.md](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/docs/01-总体架构与技术方案.md)。
- **配置/迁移/接口变更**：无数据库表结构与 HTTP 响应契约变更；`.env.example` 新增 `ES_HOST`/`ES_PORT`/`ES_INDEX_PREFIX`/`ES_JAVA_OPTS`/`ES_TLS`/`ES_TLS_VERIFY`/`ES_USER`/`ES_PASSWORD`。
- **验证结果**：`uv run ruff check .` 通过（0 errors）；`uv run mypy src` 通过（74 source files，0 issues）；`uv run pytest -v` **41 passed in 27.44s**；`docker compose --env-file .env.example config` 与 `--profile local-db` 编排校验均退出码 0。
- **遗留与下一步**：启动容器后可通过 `curl http://127.0.0.1:9200/_cat/indices/portal-logs-*?v` 核验日志入库。

### `2026-12-13` — Step 38：参照 fastapi-mysql-learning 从零重写后端分层与全量 Pydantic Schema 契约
- **完成项**：彻底删除旧版 `src/` 与 `tests/` 后从零重写 `src/portal/`（`database.py`、`main.py`、`cli.py`、`core/`、`models/`、`schemas/`、`services/`、`routers/`）与 `tests/`；所有 JSON 接口均通过 `response_model=ApiResponse[...]` 或强类型 `*Response` 模型由 FastAPI 驱动校验与序列化，所有请求体与查询参数改为显式 Pydantic `*Create`/`*Update`/`*Query` 模型（`Annotated[..., Query()]`）；同步 `alembic/env.py` 与 `alembic/versions/0001_initial_schema.py` 的 `portal.database` 引用；修复 `core/redis.py` 分布式锁超时释放的 `LockError` 防护。
- **配置/迁移/接口变更**：保持既有数据库表结构、环境变量、Redis 键空间与 HTTP 契约兼容；OpenAPI 完整暴露全站请求/响应 Schema，且响应不再泄露 `_meta` 到 `data` 内。
- **验证结果**：`uv run ruff check .` 通过；`uv run mypy src` 通过（75 source files，0 issues）；`uv run pytest -v` **16 passed in 2.92s**（涵盖契约断言、OpenAPI Schema、认证会话、各业务模块 CRUD、上游集成与 Alembic SQLite 迁移）；确认 `../portal-project` 未被改动。
- **遗留与下一步**：无。

### `2026-12-13` — Step 39：彻底清除重复造轮子与对齐 FastAPI / Pydantic 原生能力
- **完成项**：
  1. `schemas/` 全面收敛：[common.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/schemas/common.py) 统一收拢 `BlankNone`/`BlankFalse`/`BlankZero`/`BlankTrue`、`DaysWindow(IntEnum)` 与 `PaginationQuery(ge=1, le=100)`；[about.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/schemas/about.py)、[news.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/schemas/news.py)、[users.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/schemas/users.py)、[documents.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/schemas/documents.py)、[config.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/schemas/config.py)、[personal.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/schemas/personal.py)、[aistation.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/schemas/aistation.py)、[newapi.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/schemas/newapi.py)、[dify.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/schemas/dify.py)、[datahub.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/schemas/datahub.py)、[research.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/schemas/research.py) 删除全部 17 处手写 `@field_validator` 与重复 `clean_email`（统一归口 `core/security.py`），全面改用 `ConfigDict(str_strip_whitespace=True, from_attributes=True)`、`Field(min_length/max_length/pattern/ge/le)`、`Literal`、`EmailStr` 与 `TypeAdapter(AnyHttpUrl)`。
  2. 框架与库原生化：[main.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/main.py) 移除已弃用的 `ORJSONResponse`；[core/responses.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/core/responses.py) 改用 `JSONResponse`；[core/pagination.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/core/pagination.py) 删除手写 `parse_page_args` 仅保留纯切片；[services/config.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/services/config.py) 移除冗余 `orjson.loads(orjson.dumps(...))` 改用 `model_dump(mode="json")`；[services/auth/msso.py](file:///d:/myprojects/开源平台调研计划/demo/portal-backend/src/portal/services/auth/msso.py) 改用 `httpx.URL.copy_merge_params` 与共享 `async_http_request`。
  3. 路由与服务收口：全部 13 个 `routers/*.py` 补齐领域 `tags`，`news.py`/`auth.py`/`newapi.py` 改用 `Header()`、`Cookie()`、`Path(ge=1)`，各 `services/*.py` 移除与模型重复的 `days`/布尔/枚举/`page`/`key_id` 手写检查并删掉废弃 `requested_days`。
- **配置/迁移/接口变更**：无数据库表结构与环境变量变更；分页越界、非法 `days`、非法 `read` 与非数字 `key_id` 由 FastAPI/Pydantic 原生统一返回 `422 INVALID_PARAMETERS`；OpenAPI 按模块分组暴露全部 13 个 tag。
- **验证结果**：`uv run ruff check .` 通过；`uv run mypy src` 通过（75 source files，0 issues）；`uv run pytest -v` **17 passed in 3.70s**（`FastAPIDeprecationWarning` 归零）；`../portal-project` 未被改动。
- **遗留与下一步**：无。

### 更新模板（后续步骤完成时按此格式追加）
```markdown
### `YYYY-MM-DD` — Step X：<阶段标题>
- **完成项**：<核心文件与功能>
- **配置/迁移/接口变更**：<无 / 列出变更及对应文档更新>
- **验证结果**：<`uv run ruff check .` / `mypy` / `pytest` 实测命令与结果摘要>
- **遗留与下一步**：<阻塞项或下一阶段任务>
```
