# AI4S 统一门户新后端（`portal-backend`）

基于 **Python 3.11+ / FastAPI / SQLAlchemy 2.0 Async / Alembic / Redis / httpx** 重构的 AI4S 统一门户后端服务，严格对齐现有 Vue 3 前端契约（响应封套 `{code, message, request_id, data, meta}`、`ETag` / `If-Match` 乐观锁、CSRF 与同源防护、`portal_session` 会话语义），不改动原仓库前端代码即可直接承接。

---

## 核心特性与架构

- **单后端容器收拢**：合并原认证（`auth`）与业务（`business`）服务为统一 FastAPI 工厂应用（`portal.main:create_app`），前置 Nginx TLS 网关（`gateway`）。
- **会话与安全基线**：
  - Redis 托管登录态（`portal:sess:*`）与 OIDC PKCE 一次性状态（`GETDEL` 原子消费）；支持本地管理员（Argon2id / 兼容老库 PBKDF2 登录后静默升级）与外部 OIDC / MSSO 桥认证；
  - `slowapi` 对 `/admin-login` 实施失败锁定与入口限流；写接口强校验 `Origin` / `Referer` 白名单与 `X-CSRF-Token`；
  - 个人上游凭据及会话 Cookie 使用 `Fernet` 加密持久化，按用户与范围隔离缓存并配备短时熔断。
- **业务与外部平台集成**：
  - 门户自有模块：首页与前端引导（`web`）、中心概况（`about`）、新闻与 Volume 图片资产（`news`）、手册版本库（`documents`）、人员与角色（`users`）、动态平台端点配置（`config`）、个人消息与操作日志（`personal`）；
  - 五大上游适配：`integrations/{aistation, newapi, dify, research, datahub}`，公共传输、缓存与范围校验复用 `integrations/base.py`。
- **只读前端衔接**：构建容器镜像时直接只读复用 `../portal-project/frontend` 构建产物与默认开发 TLS 证书目录（可通过 `PORTAL_FRONTEND_SRC`、`PORTAL_TLS_DIR` 覆盖）。

---

## 目录结构

```text
portal-backend/
├── src/portal/
│   ├── main.py             # FastAPI 应用装配与 lifespan（DB/Redis/共享 httpx 连接池）
│   ├── cli.py              # portal-cli init|bootstrap 幂等初始化命令
│   ├── auth/               # 本地登录、OIDC/MSSO 回调、会话依赖与下游 SSO 入口
│   ├── core/               # 配置 Settings、加密、DB、Redis、日志、分页与统一响应
│   ├── db/                 # SQLAlchemy 2.0 ORM（18 张规范表）
│   ├── modules/            # about / config / documents / news / personal / users / web
│   └── integrations/       # base 公共基座 + aistation / datahub / dify / newapi / research
├── alembic/                # 数据库迁移脚本（0001_initial_schema 等）
├── scripts/
│   └── migrate_from_v1.py  # 老库（V1）只读抽数迁移与验证工具
├── docker/
│   ├── entrypoint.sh       # init（alembic + bootstrap）与 portal（uvicorn）统一入口
│   └── nginx/portal.conf   # HTTPS 反代配置（默认 8806 -> 443）
├── tests/                  # Pytest 异步回归测试套件
├── docs/                   # 架构方案、库表设计、接口契约与 DEVLOG 开发日志
├── .env.example            # 唯一统一环境变量模板
├── docker-compose.yml      # 服务编排（portal + init + gateway + redis + 可选 local-db）
├── Dockerfile              # 多阶段构建（Node 22 编译前端 + Python 3.12-slim + uv）
└── pyproject.toml          # 依赖、ruff 与 mypy 配置
```

---

## 快速开始（Docker Compose）

### 1. 准备环境变量

```bash
cp .env.example .env
```

按需修改 `.env` 中的必填安全与连接项：

| 变量 | 说明 |
| :--- | :--- |
| `PORTAL_SECRET_KEY` | 至少 32 位随机密钥，用于 Session 签名、CSRF 与 `Fernet` 凭据加密 |
| `MYSQL_PASSWORD` | 数据库密码；使用内置库时同步配置 `MYSQL_ROOT_PASSWORD` |
| `PORTAL_ADMIN_USERNAME` / `PORTAL_ADMIN_PASSWORD` | 首次 `bootstrap` 自动创建并提升 `super_admin` 的本地管理员凭据 |
| `OIDC_*` / `NEWAPI_*` / `AISTATION_*` / `DIFY_*` / `RESEARCH_*` / `DATAHUB_*` | 外部认证桥及五大业务平台接入配置（页面运行时配置优先读取 `platforms` 表） |
| `DOCS_ENABLED` | `APP_ENV=prod` 下默认 `false` 关闭 `/docs`；临时排障可设为 `true` |

### 2. 启动服务

- **开发/验证环境（随容器拉起内置 MySQL 8.4）**：

```bash
docker compose --profile local-db up -d --build
```

- **生产/外部 MySQL 8 环境（关闭内置数据库，在 `.env` 配置 `DOCKER_MYSQL_HOST` / `MYSQL_*`）**：

```bash
docker compose up -d --build
```

> 若宿主机在本地代理环境下构建镜像，可在 `docker compose build` 时附加 `--build-arg HTTP_PROXY=http://http.docker.internal:3128 --build-arg HTTPS_PROXY=http://http.docker.internal:3128`。

启动后执行流程：`init` 自动运行 `alembic upgrade head && portal-cli bootstrap` 并退出，`portal` 通过健康检查后由 `gateway` 对外暴露 `https://127.0.0.1:8806`（可通过 `PORTAL_HTTPS_PORT` 调整）。

### 3. 常用探活与管理入口

- 网关探活：`GET https://127.0.0.1:8806/healthz`
- 后端全依赖探活（MySQL + Redis）：`GET https://127.0.0.1:8806/api/healthz`、`GET https://127.0.0.1:8806/auth/healthz`
- 本地管理员登录：`GET https://127.0.0.1:8806/admin-login`

---

## 本地开发与代码检查

项目统一使用 `uv` 管理 Python 3.11+ 环境：

```bash
# 安装全部运行与开发依赖
uv sync

# 初始化数据库结构与基础数据
uv run alembic upgrade head
uv run portal-cli init

# 启动开发服务（如需在本地直接联调已构建前端 dist）
uv run uvicorn portal.main:create_app --factory --host 127.0.0.1 --port 8000

# 代码规范、静态类型与测试全量检查
uv run ruff check .
uv run mypy src scripts/migrate_from_v1.py
uv run pytest -v
```

---

## 从 V1 老库迁移数据

`scripts/migrate_from_v1.py` 对老库全程只执行只读 `SELECT`：支持先用 `--dry-run` 演练校验业务身份完整性与冲突检测，正式迁移会将老库明文令牌加密、将新闻配图提取落盘至 Volume 并校验 SHA-256、同时按业务身份防撞并自动重映射关联外键。

```bash
# 先演练核对计数与身份冲突
uv run python scripts/migrate_from_v1.py \
  --source-url "mysql+asyncmy://readonly:pass@127.0.0.1:3306/portal_v1" \
  --dry-run

# 确认无误后正式迁移（默认读取 .env 中的目标库、NEWS_ASSETS_DIR 与 PORTAL_SECRET_KEY）
uv run python scripts/migrate_from_v1.py \
  --source-url "mysql+asyncmy://readonly:pass@127.0.0.1:3306/portal_v1"
```

常用参数：`--target-url`（覆盖目标库连接串）、`--assets-dir`（覆盖图片存储目录）、`--secret-key`（覆盖加密密钥）、`--include-demo`（是否一并迁移老库演示账号与 seed 通知，默认跳过）。

---

## 相关文档索引

- 协作规范与只读红线：[AGENTS.md](AGENTS.md)
- 总体架构、技术选型与缺陷修复矩阵：[01-总体架构与技术方案.md](docs/01-总体架构与技术方案.md)
- 18 张业务表、Redis 键空间与迁移细则：[02-数据库设计与迁移方案.md](docs/02-数据库设计与迁移方案.md)
- 全量 HTTP 接口契约与上游适配说明：[03-接口契约与模块详细设计.md](docs/03-接口契约与模块详细设计.md)
- 阶段开发进度与校验记录：[DEVLOG.md](docs/DEVLOG.md)
