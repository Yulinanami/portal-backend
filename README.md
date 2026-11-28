# AI4S 统一门户后端服务（portal-backend）

本项目是 AI4S 统一门户的后端服务，采用 Python 3.11+、FastAPI、SQLAlchemy 2.0 Async、Alembic、Redis 和 httpx 构建。接口响应格式、乐观锁校验、跨站请求防护与会话规则均与现有 Vue 3 前端保持兼容，无需修改原前端仓库代码即可直接配合运行。

---

## 核心功能与架构

- **统一服务架构**：将原有认证服务与业务服务合并为单一 FastAPI 应用，通过 `portal.main:create_app` 启动，外部请求经由 Nginx 网关进行 HTTPS 转发。
- **登录与安全机制**：
  - 使用 Redis 保存会话键 `portal:sess:*` 与 OIDC 一次性校验状态，并通过读取后立即删除的原子操作防止状态重放。
  - 同时支持本地管理员登录和外部 OIDC、MSSO 单点登录，历史 PBKDF2 密码哈希会在登录成功后自动升级为 Argon2id。
  - 管理登录入口 `/admin-login` 启用失败锁定与请求频率限制，写操作接口统一校验 `Origin`、`Referer` 请求来源与 `X-CSRF-Token` 请求头。
  - 用户绑定的上游平台凭据使用 `Fernet` 加密保存，代理请求按用户与作用域缓存结果，并在上游异常时触发熔断保护。
- **业务模块与外部平台集成**：
  - 门户自有业务提供首页引导、中心概况、新闻与本地图片管理、手册文档、用户与角色管理、平台接入配置及个人消息与日志功能。
  - 外部系统适配器覆盖 `aistation`、`newapi`、`dify`、`research` 和 `datahub` 五个平台，公共请求发送、缓存与权限范围校验由 `integrations/base.py` 统一实现。
- **复用前端资源与开发证书**：构建容器镜像时直接读取 `../portal-project/frontend` 目录下的前端构建产物，并挂载 `../portal-project/src/portal/certs` 作为默认开发 TLS 证书目录。

---

## 目录结构

```text
portal-backend/
├── src/portal/
│   ├── main.py             # FastAPI 应用入口与生命周期管理
│   ├── cli.py              # 命令行工具，提供 init 与 bootstrap 初始化命令
│   ├── auth/               # 本地登录、外部单点登录回调与会话校验
│   ├── core/               # 基础配置、加密工具、数据库连接、Redis、日志与统一响应
│   ├── db/                 # SQLAlchemy 2.0 数据表模型定义
│   ├── modules/            # 业务模块，包含概况、配置、文档、新闻、个人中心、用户与首页
│   └── integrations/       # 外部平台集成封装，包含公共基类和五个上游适配器
├── alembic/                # Alembic 数据库版本迁移脚本
├── scripts/
│   └── migrate_from_v1.py  # V1 旧版数据库只读迁移与校验脚本
├── docker/
│   ├── entrypoint.sh       # 容器启动入口脚本，区分初始化与服务运行模式
│   └── nginx/portal.conf   # Nginx HTTPS 反向代理配置
├── tests/                  # Pytest 自动化测试套件
├── docs/                   # 架构设计、数据库设计、接口文档与开发日志
├── .env.example            # 环境变量配置模板
├── docker-compose.yml      # Docker Compose 服务编排配置
├── Dockerfile              # 多阶段容器构建配置
└── pyproject.toml          # 项目依赖与代码检查工具配置
```

---

## 使用 Docker Compose 快速启动

### 1. 准备环境变量

```bash
cp .env.example .env
```

请根据实际部署环境修改 `.env` 中的关键配置项：

| 变量 | 说明 |
| :--- | :--- |
| `PORTAL_SECRET_KEY` | 用于会话签名和凭据加密的核心密钥 |
| `MYSQL_PASSWORD` | 连接 MySQL 数据库使用的用户密码 |
| `PORTAL_ADMIN_USERNAME` / `PORTAL_ADMIN_PASSWORD` | 首次执行初始化命令时创建的超级管理员账号和密码 |
| `DOCS_ENABLED` | 控制是否开启系统接口文档页面 |
| `OIDC_*` 等外部接入前缀 | 外部单点登录和各业务平台的默认连接参数 |

补充说明：

- `PORTAL_SECRET_KEY` 建议使用至少 32 位的随机字符串。
- 使用内置数据库容器时，需要同时设置 `MYSQL_ROOT_PASSWORD`。
- 当 `APP_ENV` 设为 `prod` 时，`DOCS_ENABLED` 默认为 `false`，如需临时排查接口问题可改为 `true`。
- 外部平台配置前缀包括 `OIDC_`、`NEWAPI_`、`AISTATION_`、`DIFY_`、`RESEARCH_` 与 `DATAHUB_`。页面运行时的动态配置优先读取数据库 `platforms` 表，环境变量主要用于初始默认值。

### 2. 启动服务

使用内置 MySQL 8.4 数据库容器启动，适合本地开发或联调验证：

```bash
docker compose --profile local-db up -d --build
```

连接外部已有 MySQL 8 数据库启动时，先在 `.env` 中配置 `DOCKER_MYSQL_HOST` 与对应数据库凭据，再执行启动命令：

```bash
docker compose up -d --build
```

若宿主机需要通过代理访问外网构建镜像，可在执行 `docker compose build` 时通过 `--build-arg` 传入 `HTTP_PROXY` 与 `HTTPS_PROXY` 参数。

容器启动后，`init` 服务会依次运行 `alembic upgrade head` 和 `portal-cli bootstrap` 完成初始化并自动退出。随后 `portal` 服务启动并通过健康检查，Nginx 网关默认在 `https://127.0.0.1:8806` 提供访问入口，实际监听端口可通过 `PORTAL_HTTPS_PORT` 调整。

### 3. 健康检查与管理入口

- 网关健康检查：`GET https://127.0.0.1:8806/healthz`
- 后端及数据库、Redis 健康检查：`GET https://127.0.0.1:8806/api/healthz`、`GET https://127.0.0.1:8806/auth/healthz`
- 本地管理员登录页：`GET https://127.0.0.1:8806/admin-login`

---

## 本地开发与代码检查

项目统一使用 `uv` 管理 Python 3.11+ 环境：

```bash
# 安装运行与开发依赖
uv sync

# 初始化数据库结构与基础数据
uv run alembic upgrade head
uv run portal-cli init

# 启动本地开发服务
uv run uvicorn portal.main:create_app --factory --host 127.0.0.1 --port 8000

# 运行代码规范检查、类型检查与自动化测试
uv run ruff check .
uv run mypy src scripts/migrate_from_v1.py
uv run pytest -v
```

---

## 从 V1 旧版数据库迁移数据

`scripts/migrate_from_v1.py` 用于将 V1 旧版数据库的数据导入当前系统，过程中仅对旧版数据库执行只读查询。正式迁移前可以使用 `--dry-run` 参数执行预演，用于检查用户业务身份完整性和潜在冲突。正式迁移时，脚本会对旧版明文凭据进行加密、导出新闻图片并校验 SHA-256 哈希，同时按业务唯一标识匹配用户以处理主键冲突并更新外键关联。

```bash
# 演练核对数据计数与身份冲突
uv run python scripts/migrate_from_v1.py \
  --source-url "mysql+asyncmy://readonly:pass@127.0.0.1:3306/portal_v1" \
  --dry-run

# 确认无误后执行正式迁移
uv run python scripts/migrate_from_v1.py \
  --source-url "mysql+asyncmy://readonly:pass@127.0.0.1:3306/portal_v1"
```

| 参数 | 说明 |
| :--- | :--- |
| `--source-url` | 指定旧版 V1 数据库的只读连接地址 |
| `--target-url` | 覆盖默认读取的目标数据库连接地址 |
| `--assets-dir` | 覆盖新闻图片文件的本地保存目录 |
| `--secret-key` | 覆盖凭据加密使用的密钥 |
| `--include-demo` | 一并迁移旧版演示账号和初始通知 |
| `--dry-run` | 仅执行预演检查与数量统计，不写入目标库 |

补充说明：

- 未显式传入 `--target-url`、`--assets-dir` 或 `--secret-key` 时，脚本默认从项目根目录的 `.env` 文件中读取对应配置。
- 脚本默认跳过演示账号和初始通知，如需一并导入请附加 `--include-demo` 参数。

---

## 相关文档索引

- 开发协作规范与修改边界：[AGENTS.md](AGENTS.md)
- 总体架构与技术选型说明：[01-总体架构与技术方案.md](docs/01-总体架构与技术方案.md)
- 数据库表结构、Redis 键设计与迁移方案：[02-数据库设计与迁移方案.md](docs/02-数据库设计与迁移方案.md)
- HTTP 接口定义与外部平台适配说明：[03-接口契约与模块详细设计.md](docs/03-接口契约与模块详细设计.md)
- 阶段开发记录与验证结果：[DEVLOG.md](docs/DEVLOG.md)
