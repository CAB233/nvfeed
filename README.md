# nvfeed

基于 [nvchecker](https://github.com/lilydjwg/nvchecker) 的自托管软件版本订阅服务，提供周期检查、Apprise 推送、只读 JSON / Atom / Shields.io Badge 接口及零外部依赖的静态 Web 看板。

## 配置


```bash
cp configs/nvchecker.toml.example configs/nvchecker.toml
cp configs/keyfile.toml.example configs/keyfile.toml
cp configs/nvfeed.toml.example configs/nvfeed.toml
cp .env.example .env
```

- 将 `configs/nvfeed.toml` 中的 `nvchecker.config_path` 指向 `./configs/nvchecker.toml`（示例默认指向 `.example`）。
- 令牌写在 `configs/keyfile.toml`；通知渠道写在 `.env`，并在 `configs/nvfeed.toml` 中通过 `${ENV_VAR}` 引用（空值自动忽略）。
- `[notify.groups]` 中 `default` 用于版本更新，`health` 用于连续失败告警；`[notify.options].aggregate = true` 可将同组同轮多个更新合并为一条摘要；单个包可在 `[packages.<id>]` 中设 `notify = []` 静音或指定其他分组。

## 运行

### 本地（uv）

需要 Python >= 3.12 与 [uv](https://docs.astral.sh/uv/)：

```bash
uv sync
uv run nvfeed validate -c configs/nvfeed.toml
uv run nvfeed check -c configs/nvfeed.toml --all
uv run nvfeed serve -c configs/nvfeed.toml
```

### 容器

镜像基于 Alpine 构建，预装 `git`、`curl`、`jq`、`py3-curl` 与 `nvchecker[pypi]`

```yaml
services:
  nvfeed:
    build: .
    ports:
      - "8000:8000"
    volumes:
      - ./configs:/app/configs:ro
      - ./data:/app/data
    env_file:
      - .env
    restart: unless-stopped
```

## CLI

| 命令 | 说明 |
| --- | --- |
| `nvfeed serve [-c configs/nvfeed.toml] [--host ...] [--port ...]` | 启动只读 Web/API 与后台调度器 |
| `nvfeed check [-c configs/nvfeed.toml] [pkg_ids...] [--all]` | 执行单轮检查（默认仅检查到期包，可指定 ID 或 `--all`） |
| `nvfeed validate [-c configs/nvfeed.toml]` | 校验配置文件并提示孤立的 `[packages.<id>]` 覆盖项 |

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
| `/feeds/all.xml` | Atom 1.0 | 最近 50 条发布事件 |
| `/feeds/category/{category}.xml` | Atom 1.0 | 按分类过滤的 Atom 订阅 |
| `/feeds/sub.xml?ids=a,b` | Atom 1.0 | 按指定包过滤的 Atom 订阅 |
| `/health` | JSON | 服务健康状态与包统计（`ok` / `stale` / `error` / `pending`） |

```bash
curl -s http://localhost:8000/v1/pkg/vscode.json | jq -r '.version'
curl -i -H 'If-None-Match: "<etag>"' http://localhost:8000/v1/all.json
```

Shields.io 徽章示例：

```markdown
![vscode](https://img.shields.io/endpoint?url=https://your-domain.example/v1/badges/vscode.json)
```
