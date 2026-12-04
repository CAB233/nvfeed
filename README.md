# nvfeed

基于 [nvchecker](https://github.com/lilydjwg/nvchecker) 的自托管软件版本订阅服务，提供周期检查、Apprise 推送、只读 JSON / Atom / Shields.io Badge 接口及零外部依赖的静态 Web 看板。

## 配置

### 配置文件

| 文件 | 必需 | 说明 |
| --- | --- | --- |
| `nvfeed.toml` | 是 | `nvfeed` 主配置，通过 `-c <路径>` 指定（模板：`config/nvfeed.toml.example`） |
| `nvchecker.toml` | 是 | 原生 `nvchecker` 监控清单，由 `nvfeed.toml` 的 `nvchecker.config_path` 指向，运行时保持只读（模板：`config/nvchecker.toml.example`） |
| `keyfile.toml` | 否 | 原生 `nvchecker` 令牌文件，在 `nvchecker.toml` 的 `[__config__].keyfile` 中引用（须包含 `[keys]` 表头；相对路径基于 `nvchecker.toml` 所在目录解析，文件不存在时自动忽略；模板：`config/keyfile.toml.example`） |
| `.env` | 否 | 敏感环境变量，供 `nvfeed.toml` 中 `${ENV_VAR}` 引用（如 Apprise 通知地址；模板：`.env.example`） |

> 通用规则：
> - `nvfeed.toml` 中所有字符串值均支持 `${ENV_VAR}` 展开；未设置的变量展开为空字符串。
> - 时长项使用正整数加单位 `s` / `m` / `h` / `d`（不区分大小写，如 `30s`、`5m`、`6h`、`1d`）。

### `nvfeed.toml` 配置项

#### `[server]` — HTTP 服务与站点信息

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `host` | `"0.0.0.0"` | 监听地址（可被 `nvfeed serve --host` 覆盖） |
| `port` | `8000` | 监听端口，`1`–`65535`（可被 `nvfeed serve --port` 覆盖） |
| `base_url` | `"http://localhost:8000"` | 对外访问根地址，用于 Atom 订阅与 `/v1/index.json` 中生成完整链接 |
| `site_title` | `"nvfeed"` | 看板标题、Atom 订阅前缀与 `/v1/index.json` 的 `site_title` |

#### `[nvchecker]` — nvchecker 调用与热重载

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `config_path` | `"./config/nvchecker.toml"` | 原生 `nvchecker.toml` 路径；相对路径优先按 `nvfeed.toml` 所在目录解析，否则按当前工作目录解析（示例配置默认指向 `.example`，使用前请改为实际文件） |
| `auto_reload` | `true` | 是否由后台调度器轮询检测 `nvfeed.toml` 与 `nvchecker.toml` 变更并热重载 |
| `reload_interval` | `"30s"` | 检测配置文件变更的轮询间隔（时长） |
| `command` | `"nvchecker"` | 调用 `nvchecker` 的可执行文件名或绝对路径 |

#### `[database]` — SQLite 存储

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `path` | `"./data/nvfeed.db"` | SQLite 数据库文件路径（自动创建父目录，以 WAL 模式运行） |

#### `[defaults]` — 软件包默认策略

所有在 `nvchecker.toml` 中定义的软件包都会自动继承以下默认值，无需在 `[packages.<id>]` 中重复声明：

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `interval` | `"6h"` | 正常情况下的周期检查间隔（时长） |
| `category` | `"uncategorized"` | 默认分类，用于看板筛选、`/v1/sub.json` 与 `/feeds/category/{category}.xml` |
| `notify` | `["default"]` | 检测到新版本时推送的 `[notify.groups]` 分组名列表 |
| `notify_on_init` | `false` | 软件包首次获取版本时是否记录发布事件并发送通知 |
| `failure_alert_threshold` | `3` | 连续失败告警阈值（`>= 1`）：失败期间保留上次有效版本并按 `5m, 10m, 20m...`（上限为 `interval`）指数退避重试；未达阈值时状态为 `stale`，达到阈值时转为 `error` 并向 `health` 分组发送一次告警 |

#### `[notify.groups]` 与 `[notify.options]` — Apprise 通知

- **`[notify.groups]`**：`<分组名> = ["<Apprise URL>", ...]`，支持 `${ENV_VAR}`，展开后的空值会自动忽略（详见 [Apprise URL 格式](https://github.com/caronc/apprise/wiki)）。
  - `default`：`[defaults].notify` 默认使用的版本更新推送分组。
  - `health`：保留分组名，软件包连续失败达到 `failure_alert_threshold` 时向此分组发送告警。
  - 可自由定义其他分组名并在 `[packages.<id>].notify` 中引用。

| 配置项（`[notify.options]`） | 默认值 | 说明 |
| --- | --- | --- |
| `aggregate` | `true` | `true` 时将同一分组在单轮检查中的多条更新合并为一条摘要；`false` 时逐条推送 |
| `max_retries` | `3` | 单次通知发送失败时的最大重试次数（`>= 1`） |

#### `[packages.<id>]` — 单包元数据与策略覆盖（可选）

`<id>` 需与 `nvchecker.toml` 中的节名一致；若存在 `nvchecker.toml` 中没有的 `<id>`，`nvfeed validate` 会给出孤立配置提示。

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `name` | 包 `<id>` | 展示名称（看板、JSON API、Atom、Badge） |
| `category` | 继承 `[defaults].category` | 覆盖该包分类 |
| `homepage` | 无 | 项目主页链接，显示在看板与 `/v1/pkg/{id}.json` |
| `tags` | `[]` | 标签列表，用于看板搜索与 `/v1/sub.json?tag=...` 筛选 |
| `interval` | 继承 `[defaults].interval` | 覆盖该包检查间隔（时长） |
| `notify` | 继承 `[defaults].notify` | 覆盖通知分组列表；设为 `[]` 可关闭该包更新推送 |

## 运行

### 本地（uv）

需要 Python >= 3.12 与 [uv](https://docs.astral.sh/uv/)：

```bash
uv sync
uv run nvfeed validate -c nvfeed.toml
uv run nvfeed check -c nvfeed.toml --all
uv run nvfeed serve -c nvfeed.toml
```

### 容器

镜像基于 Alpine 构建，预装 `git`、`curl`、`py3-curl` 与 `nvchecker[pypi,jq]`

```yaml
services:
  nvfeed:
    build: .
    ports:
      - "8000:8000"
    volumes:
      - ./config:/app/config:ro
      - ./data:/app/data
    env_file:
      - .env
    restart: unless-stopped
```

## CLI

| 命令 | 说明 |
| --- | --- |
| `nvfeed serve -c nvfeed.toml [--host ...] [--port ...]` | 启动只读 Web/API 与后台调度器 |
| `nvfeed check -c nvfeed.toml [pkg_ids...] [--all]` | 执行单轮检查（默认仅检查到期包，可指定 ID 或 `--all`） |
| `nvfeed validate -c nvfeed.toml` | 校验配置文件并提示孤立的 `[packages.<id>]` 覆盖项 |

## HTTP API 与订阅

所有接口均为只读 `GET` / `HEAD`，开启 `Access-Control-Allow-Origin: *`，JSON 接口支持 `ETag` / `If-None-Match`（`304 Not Modified`）与 `Cache-Control: public, max-age=60`。

| 路径 | 格式 | 说明 |
| --- | --- | --- |
| `/` | HTML | 只读看板（本地搜索、分类/状态筛选、复制订阅链接） |
| `/v1/pkg/{pkg_id}.json` | JSON | 单包扁平版本信息（顶层含 `version` 字段） |
| `/v1/all.json` | JSON | 全量包字典 |
| `/v1/index.json` | JSON | 站点信息、状态统计与分类/包索引 |
| `/v1/sub.json` | JSON | 条件订阅，支持 `ids=a,b`、`category=`、`tag=`、`status=` |
| `/v1/badges/{pkg_id}.json` | JSON | [Shields.io Endpoint](https://shields.io/badges/endpoint-badge) 徽章数据 |
| `/feeds/atom.xml` | Atom 1.0 | 全部包最近 50 条发布事件 |
| `/feeds/category/{category}.xml` | Atom 1.0 | 按分类过滤的 Atom 订阅 |
| `/feeds/sub.xml?ids=a,b` | Atom 1.0 | 按指定包过滤的 Atom 订阅 |

```bash
curl -s http://localhost:8000/v1/pkg/vscode.json | jq -r '.version'
curl -i -H 'If-None-Match: "<etag>"' http://localhost:8000/v1/all.json
```

Shields.io 徽章示例：

```markdown
![vscode](https://img.shields.io/endpoint?url=https://your-domain.example/v1/badges/vscode.json)
```
