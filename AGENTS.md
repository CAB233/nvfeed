# AGENTS.md

`nvfeed`：基于 `nvchecker` 的自托管软件版本订阅服务，提供只读 JSON / Atom / Shields.io Badge / Web 看板与 Apprise 推送。

## 核心约束

- **严格配置分离（零锁定）**：`config/nvchecker.toml` 必须保持 100% 原生 `nvchecker` TOML 格式且运行时绝不修改；`nvfeed.toml` 仅存放服务、数据库、通知配置及可选的 `[packages.<id>]` 覆盖（未列出软件包自动继承 `[defaults]`）。
- **严格只读 HTTP 与 Web**：仅暴露 `GET` / `HEAD` 路由（`OPTIONS` 由 CORS 处理），禁止写入接口、管理表单或认证界面；运维操作统一通过 CLI 与配置热重载完成。
- **陈旧保护（Stale Protection）**：检查失败仅递增 `consecutive_failures` 并按 `stale` -> `error` 状态退避重试，绝不覆盖最近一次有效 `version`。
- **子进程隔离**：通过 `asyncio.create_subprocess_exec` 调用 `nvchecker --logger json` 执行临时子集配置（`write_subset_nvchecker_config`），禁止直接调用 `nvchecker` 内部 Python API。
- **轻量单进程栈**：Python (>=3.12) + SQLite（`WAL` 模式）；`src/nvfeed/templates/index.html` 无前端构建流程且禁止引入外部 CDN 资源。
- **接口稳定与密钥隔离**：保持 `/v1/pkg/{id}.json` 顶层扁平 `version` 字段、`ETag`/`304` 与 `Allow-Origin: *` CORS；令牌和通知 URL 保存在 `.env`（`${ENV_VAR}` 展开）与 `config/keyfile.toml`。

## 模块索引

- `src/nvfeed/models.py`：Pydantic 模型（`PackageMeta`、`MergedPackageConfig`、`CheckResult`、`PackageRecord`、`ReleaseEvent`、`NotificationLog`）。
- `src/nvfeed/settings.py`：`nvfeed.toml` 加载器、`${ENV_VAR}` 展开与 `parse_duration`。
- `src/nvfeed/nvconfig.py`：原生 `nvchecker.toml` 解析、配置合并与临时子集写入。
- `src/nvfeed/db.py`：`aiosqlite` 异步存储（`packages`、`release_events`、`notification_logs`）。
- `src/nvfeed/runner.py`：`nvchecker --logger json` 子进程执行器与结果/错误解析。
- `src/nvfeed/notifier.py`：Apprise 通知分发器（单条/聚合版本推送与 `health` 告警）。
- `src/nvfeed/scheduler.py`：配置 `auto_reload`、互斥锁检查循环与失败重试调度。
- `src/nvfeed/feeds.py`：标准库 `xml.etree.ElementTree` 确定性 Atom 1.0 生成器。
- `src/nvfeed/i18n.py`：看板中英文字典与 `Accept-Language` 语言协商。
- `src/nvfeed/api.py`：只读 FastAPI 路由（`/`、`/static/*`、`/favicon.ico`、`/v1/*`、`/feeds/*`）、CORS 与 `ETag`/304。
- `src/nvfeed/templates/index.html` 与 `src/nvfeed/static/`（`style.css`、`app.js`、`favicon.svg`）：无构建依赖的只读看板模板与静态资源。
- `src/nvfeed/main.py`：`argparse` CLI 入口（`nvfeed serve`、`nvfeed check`、`nvfeed validate`）。
- `config/*.example`：原生 `nvchecker.toml`、`keyfile.toml` 与 `nvfeed.toml` 示例配置。
- `tests/`：单元与集成测试套件（`test_config`、`test_db`、`test_runner`、`test_notifier`、`test_scheduler`、`test_feeds`、`test_api`）。

## 常用命令

```bash
uv sync --all-extras                              # 安装运行与开发依赖
uv run pytest -v                                  # 运行全量测试套件
uv run nvfeed validate -c nvfeed.toml     # 校验配置并检查孤立覆盖项
uv run nvfeed check -c nvfeed.toml --all  # 手动执行一次全量包检查
uv run nvfeed serve -c nvfeed.toml        # 启动 API、看板与后台调度器
```

## 提交前检查

- `uv run pytest -v` 全量通过且无回归。
- `config/nvchecker.toml.example` 不含任何 `nvfeed` 私有字段，且可由原生 `nvchecker` 独立加载。
- 全部 HTTP 路由保持严格只读（`GET`/`HEAD`/`OPTIONS`，写请求返回 `405`），`index.html` 无 `<form>` 与外部 CDN。
- 陈旧保护机制及 `/v1/pkg/{id}.json` 扁平格式（`ETag`/304、CORS）保持完整。
