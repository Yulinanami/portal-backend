# AI4S 统一门户新后端（`portal-backend`）项目规范与上下文导航

> 本文件位于工程根目录，供 Antigravity 等 AI 编程助手在每次进入本工作区会话时自动加载项目目标、不可逾越的边界与权威设计文档索引。（注：在 IDE 中直接以 `portal-backend` 作为工作区根目录或工作目录时自动生效。）

---

## 1. 项目目标与架构定位

- **核心使命**：在独立目录 `portal-backend` 下，使用 **Python 3.11+ / FastAPI / SQLAlchemy 2.0 (Async) / Alembic / Redis / httpx** 从 0 重写 AI4S 统一门户后端，**100% 保持既有 HTTP 契约、响应封套（`{code, message, request_id, data, meta}`）、乐观锁（`ETag` / `If-Match`）与安全机制**，确保现有前端无需改动即可接入。
- **关键决策（不可擅自更改）**：
  1. **不重复造轮子**：优先使用成熟开源库（`pydantic-settings`、`joserfc`、`pwdlib[argon2]`、`cryptography.fernet`、`slowapi`、`tenacity`、`structlog`、`asgi-correlation-id`、`orjson`、`filetype`、`defusedcsv`、`markdown-it-py`、`uv`）。
  2. **容器收拢与基础设施**：合并原 `auth` + `business` 为单后端容器 `portal`，前置 `gateway`（Nginx TLS），引入 `redis:7-alpine` 托管会话 / 限流 / 隔离缓存 / 分布式锁，对接既有 `MySQL 8`（另提供 `--profile local-db` 本地开发数据库）。
  3. **配置统一**：唯一静态 `.env` + 数据库运行时平台配置（Redis `portal:config:snapshot` 缓存），彻底废除多份 `.env`、`platforms.local.json` 与运行时改写 `os.environ`。
  4. **从 0 建表 + 只迁数据**：重建 18 张精简规范业务表，`news_assets` 图片二进制落 Docker Volume 目录，通过 `scripts/migrate_from_v1.py` 只读抽取并清洗迁移老库有效数据。
  5. **外部桥梁与已确认口径**：
     - 继续对接外部已部署 OIDC / MSSO 桥及各平台 SSO 入口，不在本项目重建桥。
     - 彻底剔除 `demo_data.json` 假人/假账单兜底；科研/数据未配置接入时返回真实空列表与 `not_connected` 状态（`as_of` 为东八区当日 `'YYYY-MM-DD'`）。
     - `GET /api/v1/operation-logs` **沿用原后端 `super_admin` 查全站、其余角色查本人**口径。
     - Dify `/api/v1/favorites` 必须使用个人控制台会话实时读取，未授权个人会话直接返回 `503`；NewAPI 揭示明文接口将上游 `401`/`403` 统一映射为门户 `403`（防触发前端跳转 `/login`）。

---

## 2. 不可违背的红线（Hard Boundaries）

1. **原工程 `../portal-project` 全目录严格只读**：不得修改、删除、重构其中的任何后端代码、脚本或前端 Vue/JS/CSS 源码；前端仅在构建镜像或部署时只读复用其构建产物。
2. **禁止范围外扩展与伪造兜底**：未经明确授权，不新增文档/脚本/兼容假数据，不恢复已废弃表（如旧版会话表、`compute_*`、`seed_*` 等）。
3. **安全基线不得降级**：写请求强校验同源/白名单 `Origin`/`Referer` 与 `X-CSRF-Token`；敏感凭据密文存库与 Redis；外部请求统一禁止默认 `verify=False` 与无界缓存。

---

## 3. 必读权威文档与开发日志（按需精准查阅）

新会话开展任何设计、编码、迁移或测试工作前，**先核对进度日志，再按模块查阅对应设计文档**：

1. **开发进度与决策日志**：`docs/DEVLOG.md`
   - **硬性要求**：每次新会话先读取当前阶段与待办清单；**每完成一个实施步骤或做出架构/接口变更，必须同步更新 `docs/DEVLOG.md`**，确保进度可追踪、可交接。
2. **总体架构、组件选型、配置字典与缺陷修复矩阵**：`docs/01-总体架构与技术方案.md`
3. **18 张表结构、Redis 键空间与老库 ETL 迁移规则**：`docs/02-数据库设计与迁移方案.md`
4. **全量 HTTP 路由契约、响应边界与五大上游平台适配细节**：`docs/03-接口契约与模块详细设计.md`

---

## 4. 工程开发与交付检查规约

- 包管理与工具链统一使用 `uv`；提交或汇报某阶段完成前，需实跑对应验证并通过：
  - `uv run ruff check .`
  - `uv run mypy src`
  - `uv run pytest -v`
- 任何需要变更既有接口语义、表结构或环境变量字典的改动，先更新对应 `docs/*.md` 与 `docs/DEVLOG.md`，经确认后再修改代码。

---

## 5. 库优先与反模式红线

1. **能用成熟封装就不手写**：HTTP 传输、OIDC、缓存、限流、文件格式识别、CSV/Markdown 解析、邮箱校验、SQL 模糊匹配等通用能力一律用成熟库的**既有封装形式**（装饰器、中间件、类型注解），不在业务层重写协议细节。已落地示例：`filetype`、`defusedcsv`、`markdown-it-py`、`redis.asyncio.lock.Lock`、`slowapi` 装饰器、`email-validator`、`SQLAlchemy.icontains(autoescape=True)`、进程级共享 `httpx.AsyncClient`。
2. **不要为了“干净”拆掉现成封装**：库自带的装饰器/中间件即使内部用到私有属性，也比自己接线一套等价机制更好。确需绕开时先证明“库的该封装无法满足需求”，并在 DEVLOG 写明理由；禁止一边说着“用库”一边把库拆成底层 API 重写。
3. **禁止空转封装**：不写只做转发的函数（`def f(x): return g(x)`），不写「为常量再包一层」（如 `_blank_to_none` 仅调用 `_empty_to(value, None)`）。判断标准：删掉它之后调用处是否更清楚？如果不是，它就不该存在。语义化的一行封装（如路由里 `return ok_response(...)`）例外。
4. **禁止手写库已有的转换或校验**：布尔字符串真值表、数字解析、LIKE 通配符转义、邮箱格式、分页切片、请求体类型校验，均交给库（`BeforeValidator`、`icontains(autoescape=True)`、`EmailStr`/`email-validator`、`parse_page_args`、Pydantic 模型）。同一规则只允许存在一处实现。
5. **禁止重复实现工具函数**：同一工具被 ≥2 处使用就必须上收到 `core/` 或 `integrations/base.py`，不得在兄弟模块各复制一份（`_requested_days`、`_day`、`TASK_DONE_STATES` 都踩过）。
6. **禁止重复校验**：请求体已由 Pydantic 模型保证类型后，service 不得再写一遍 `isinstance` / 字符串真值判断；模型与业务各管一层——模型管类型与必填，service 管业务规则（长度、状态机、唯一性）。
7. **新增依赖前先核对既有依赖**：不得声明了却从未使用（`Authlib` 是反例），也不得为一个小函数引入重依赖；引入前确认是否为纯 Python、是否需要系统库。
8. **契约相关逻辑不换库**：统一响应封套、`ETag`/`If-Match` 乐观锁、`Origin`/`CSRF` 校验、院网私有 SSO 协议、老库 ETL 映射，均以现有实现为准；引入会改变 HTTP 响应形态的库视为违规。

**交付前自查（每条改动都要过一遍）**：

- 本次新增的每个函数，能不能用一行现有调用替掉？有没有只做转发的？
- 手写的解析/校验，是否对应某个库方法或已有工具？
- 同类实现是否在别的模块已经存在？
- 有没有读写库的私有属性？
- 模型已经保证的类型，service 里是否又判断了一遍？
