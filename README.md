# Open Context Memory

[项目官网](https://open-context-memory.github.io/) · [连接指南](https://open-context-memory.github.io/guide.html#connect) · [系统架构](https://open-context-memory.github.io/architecture.html) · [GitHub 仓库](https://github.com/open-context-memory/open-context-memory)

面向小规模自托管的 Agent Memory 兼容服务。使用 Python 3.12。REST 与 MCP 共享身份、会话、知识图和文件处理队列。设计及证据见 [spec](spec_agent_memory.md)。本项目独立实现，未获官方兼容认证。

## Docker Quickstart

安装 Docker 后，运行以下命令即可启动。Docker 会自动拉取适合本机的公开镜像（Linux AMD64 或 ARM64），无需登录 GitHub。默认使用 SQLite 和离线检索。

```bash
docker run -d --name open-context-memory \
  --restart unless-stopped \
  -p 127.0.0.1:18120:8080 \
  -v open-context-data:/data \
  ghcr.io/open-context-memory/open-context-memory:latest
```

首次启动后打开 [本地服务](http://127.0.0.1:18120/) 注册个人账号，即可[用 Codex 登录](#用浏览器授权)。服务只监听本机，数据保存在 `open-context-data` 卷中。停止和再次启动分别用 `docker stop open-context-memory` 与 `docker start open-context-memory`。

### 可选的演示数据

如需运行下方 API Key 示例，在一个新的私有目录中执行一次。以下命令适用于 macOS 或 Linux 的 shell。

```bash
(umask 077; set -C; docker exec open-context-memory python demo.py > .quickstart.env)
```

看到 `Recall OK: The launch codename is Kingfisher.` 表示写入和检索成功。若首次执行时服务还未就绪，请确认 `.quickstart.env` 是空文件，移走它后重试。请保管好 `.quickstart.env`，不要提交或分享。使用个人账号和 OAuth 可跳过这一步。

### Docker Compose

如需自定义配置，在空目录中下载 Compose 文件并启动服务。此方案与上面的 `docker run` 使用独立数据卷，任选其一。

```bash
curl -fsSLO https://raw.githubusercontent.com/open-context-memory/open-context-memory/main/docker-compose.yml &&
docker compose up -d --wait
```

可用 `.env` 配置端口、数据库和模型。更新前先备份，再执行 `docker compose pull && docker compose up -d --wait`。如需固定版本，将 `OCM_IMAGE` 设为带 `sha-<完整提交哈希>` 或已发布版本标签的完整镜像地址。Compose 生成演示数据时将上方的 `docker exec open-context-memory` 换成 `docker compose exec -T memory`。

### 从源码构建

开发者可使用 Git 和 Docker Compose v2（支持 `--wait`）在本机构建并自动验证演示数据。源码目录的 `docker-compose.override.yml` 会启用本地构建，不会修改已拉取的发行镜像。

```bash
git clone https://github.com/open-context-memory/open-context-memory.git
cd open-context-memory
./quickstart.sh
```

### 连接方式

**REST 和 MCP 是接口，API Key 和 OAuth 用来授权。** 按使用场景选择一种方式即可。

| 使用场景 | 接口与授权 | 从这里开始 |
| --- | --- | --- |
| 用 Codex 访问个人记忆 | MCP + OAuth 授权码（PKCE） | [用浏览器授权](#用浏览器授权) |
| 在 SSH 终端使用 Codex，想用手机确认 | MCP + OAuth 设备码 | [用设备码登录终端](#用设备码登录终端) |
| 用脚本或后端服务读写记忆 | REST + API Key | [用 curl 检索](#rest-快速验证) |
| 给 MCP 客户端配置固定密钥 | MCP + API Key | [用 Codex 连接](#mcp-快速验证) · [通用 JSON 配置](#客户端) |
| 开发让用户自行授权的应用 | REST 或 MCP + OAuth 授权码（PKCE） | [注册、授权与撤销](#oauth-授权与撤销) |

**想让不同客户端看到同一份记忆？** 请使用同一用户和同一 Context。演示密钥访问 `demo / quickstart`，OAuth 访问网页账号的 `default`，所以登录后查不到演示用的 Kingfisher。要让脚本和 Codex 共享个人记忆，请在同一网页账号的「访问管理」中取得 API Key，在脚本环境中设置 `SURREAL_MEMORY_API_KEY` 和 `SURREAL_MEMORY_CONTEXT_ID=default`，不要再加载演示凭据。

OAuth 令牌只适用于授权时指定的资源（`/mcp` 或 `/api/v1`），设备码仅支持 `/mcp`。

### REST 快速验证

在生成 `.quickstart.env` 的目录中加载演示凭据，检索刚才写入的记忆。返回的 `hits` 中应包含 Kingfisher。

```bash
. ./.quickstart.env
curl -fsS "$SURREAL_MEMORY_URL/api/v1/$SURREAL_MEMORY_CONTEXT_ID/query" \
  -H "Authorization: Bearer $SURREAL_MEMORY_API_KEY" \
  --json '{"query":"Kingfisher","mode":"bm25"}'
```

### MCP 快速验证

使用演示密钥连接 Codex，无需执行 OAuth 登录。在生成 `.quickstart.env` 的目录中运行以下命令，之后每次启动 Codex 前都要在当前终端加载凭据。

```bash
. ./.quickstart.env
codex mcp add memory-demo --url "$SURREAL_MEMORY_URL/mcp" \
  --bearer-token-env-var SURREAL_MEMORY_API_KEY
codex
```

添加服务只需一次。在 Codex 中试着说「请用 memory-demo 的 recall 工具搜索 Kingfisher」，应能查到 `The launch codename is Kingfisher.`。

## Codex MCP 登录

启动[容器](#docker-quickstart)后，安装 Codex CLI，打开 [本地服务](http://127.0.0.1:18120/) 注册或登录。服务没有默认账号，注册时需设置 8 至 256 个字符的密码。以下两种 OAuth 流程任选一种。

### 用浏览器授权

```bash
codex mcp add memory --url http://127.0.0.1:18120/mcp
```

如果添加时未自动登录，执行 `codex mcp login memory`。核对浏览器中的回调地址和资源后按需授权，默认请求读取和写入。授权后运行 `codex mcp list` 查看配置。

需要只读时用 `codex mcp login memory --scopes memory:read`。退出本地登录用 `codex mcp logout memory`，服务端撤销请到网页「已授权应用」。

[Codex CLI](https://developers.openai.com/codex/mcp/) 支持 `codex mcp login memory --no-browser` 时，也可以在另一台机器打开命令给出的网址，授权后把完整回调网址粘回终端。即使回调页无法加载也可以复制地址栏内容。回调含一次性授权码，请勿分享。

### 用设备码登录终端

终端没有浏览器时，可用项目自带的 [设备码助手](device_login.py)。安装 uv。若使用预构建镜像，先执行 `docker cp open-context-memory:/app/device_login.py .` 取得助手，再在该文件所在目录运行以下命令。先将两处域名换成终端和手机都能访问的 [HTTPS 服务地址](#oauth-授权与撤销)。第一条命令只需执行一次。

```bash
codex mcp add memory-device --url https://memory.example.org/mcp --bearer-token-env-var OCM_MCP_TOKEN
uv run --with httpx python device_login.py --url https://memory.example.org --run codex
```

在手机或电脑浏览器打开终端显示的 `/device` 地址，登录并输入自己终端上的 8 位短码，核对应用名、设备码、访问资源与权限。批准后助手自动启动 Codex，无需粘贴回调网址。短码 10 分钟内有效。只在本机使用时，将示例的 `https://memory.example.org` 换成 `http://127.0.0.1:18120`。手机上的回环地址指向手机本身。

助手通过 `OCM_MCP_TOKEN` 将访问令牌传给指定命令，不在磁盘保存凭证。访问令牌最长有效 1 小时，过期后重新运行助手。每次运行会注册独立客户端，在「已授权应用」可逐个撤销。设备码登录无需执行 `codex mcp login`。

## 浏览器账号

启动后打开 http://127.0.0.1:18120/ 。注册使用邮箱和两次密码，无邮件验证。邮箱仅作账号名。每个账号自动创建独立用户，Context 为 default，浏览器密钥为 writer。登录后可显示、复制或轮换密钥。轮换后旧密钥立即失效，其他独立密钥不变。浏览器会话持续 12 小时。

开放服务即开放注册。浏览器账号的 API Key 另存加密副本以供再次查看。请保护并备份身份库和相邻的 memory.db.fernet 文件。使用 HTTPS 反向代理时设置 MEMORY_SECURE_COOKIE=1。根路径在浏览器中显示页面，普通 JSON 请求仍返回服务状态。

## 我的记忆

登录后打开「我的记忆」，按内容、来源或实体搜索，点选属性、关系、事件、原文、实体或待确认记录。网页账号按主体权限访问自己的 default 分区，独立 API Key 的权限与网页会话分开。删除是软删除，相关旧版本和有明确依赖的派生记录也会退出当前检索。会话和文档原件仍保留。新上传文档可定位到提取片段，旧记录缺少定位信息时仅显示来源。见 [设计文档](docs/memory-browser.md)。

### 本机 Ollama

确保 Ollama 已运行并已有对应模型。启动应用前设置以下环境变量，关闭已有模型网关的密钥。Docker Desktop 连接宿主机时将 127.0.0.1 替换为 host.docker.internal。

```bash
export MEMORY_PROVIDER=ollama
export MEMORY_MODEL_URL=http://127.0.0.1:11434/v1
export MEMORY_MODEL=qwen3.5:2b
export MEMORY_EMBED_MODEL=bge-m3
unset MEMORY_MODEL_KEY
```

抽取请求使用 JSON 模式，聊天请求保持文本。浏览、筛选、删除无需模型在线。当前向量检索按请求计算候选向量。

## 管理演示环境

运行演示脚本会为 `demo / quickstart` 创建 writer 密钥，把三个客户端变量保存在本机 `.quickstart.env`（权限 600，源码仓库已忽略此文件）。请勿分享此文件。重复运行 `./quickstart.sh` 会复用密钥和示例记忆。修改监听地址后同步更新文件中的 URL。若删除了卷或撤销了密钥，请移走旧凭据文件，按下方说明手动签发。Compose 部署停止用 `docker compose down`，再次启动用 `docker compose up -d --pull never --wait`。

## 手动部署与自定义用户

以下为源码仓库中的 Compose 示例。默认监听本机 18120，先确认端口可用。远程客户端可通过 HTTPS 反向代理访问，代理需保留 Authorization，允许 /mcp 的 POST 与事件流。

```bash
cp .env.example .env
docker compose up -d --build
curl -fsS http://127.0.0.1:18120/api/v1/health
export SURREAL_MEMORY_URL=http://127.0.0.1:18120
export SURREAL_MEMORY_CONTEXT_ID=my_project
SURREAL_MEMORY_API_KEY="$(docker compose exec -T memory python auth.py create alice "$SURREAL_MEMORY_CONTEXT_ID" laptop)"
export SURREAL_MEMORY_API_KEY
```

首次签发仅显示一次明文，请保存到密钥管理器。命令替换将其放入当前 shell。第二个用户可在独立终端把 alice 换成 bob。Context 可自定义，建议使用字母、数字、下划线或短横线。同一用户和 Context 的不同键名共享一个分区。更换任一维度得到独立分区。重用完全相同的用户名、Context 和键名会报冲突。管理员仅管理本分区。签发普通客户端时在 create 命令最后加 --role writer 或 --role reader。writer 可写入、上传和聊天，删除与遗忘需要 memory:forget，替换文件还需 memory:write，维护需要 admin。reader 可搜索及读取原文。三档均可签发自身权限以内的新键。撤销单个键不会撤销它此前签发的其他键。

```bash
api="$SURREAL_MEMORY_URL/api/v1/$SURREAL_MEMORY_CONTEXT_ID"
curl -fsS -H "Authorization: Bearer $SURREAL_MEMORY_API_KEY" "$api/me"
curl -fsS -H "Authorization: Bearer $SURREAL_MEMORY_API_KEY" "$api/facts" --json '{"text":"Alice is the CTO.","infer":"full"}'
curl -fsS -H "Authorization: Bearer $SURREAL_MEMORY_API_KEY" "$api/query" --json '{"query":"Alice"}'
curl -fsS -H "Authorization: Bearer $SURREAL_MEMORY_API_KEY" -F file=@README.md "$api/documents"
```

POST /keys/{name}/rotate 返回新 key，旧键不能再发起请求。DELETE /keys/{name} 撤销。停机使用 docker compose down，保留 data 卷。升级前停机备份卷和外部数据库，回滚时恢复相同版本代码和对应快照。不要删除 data 卷，使用 SurrealDB 时密钥映射也在此卷。更改存储后端不会迁移旧记忆。

## Memory Schema

v0.3.0 内置个人档案、偏好、事实、关系、事件、决策、指令和工作记忆。自然语言可自动分类，也可以直接把下面的参数传给 MCP 的 `remember` 或 REST 的 `POST /facts`：

```json
{"schema":"preference","subject":"person/self","data":{"domain":"communication","key":"language","value":"zh-CN"}}
```

再用 `recall` 传入 `{"schema":"preference"}` 查看生效偏好。网页可以确认推断、处理冲突和管理模板。[完整接口、任务上下文及模板示例](docs/memory-schema.md)。

## 客户端

Python 安装 surrealdb[memory] 后按 [sdk_smoke.py](sdk_smoke.py) 的 connect() 使用三个变量。直接执行脚本会启动独立临时测试服务。MCP 使用 Streamable HTTP，URL 为 SURREAL_MEMORY_URL 后接 /mcp，Authorization 为 Bearer 加空格和 SURREAL_MEMORY_API_KEY。Context 由键确定，显式 context_id 必须匹配。若客户端不支持变量替换，请在客户端安全配置中填入实际值。示例适用于支持 env 插值的客户端。

```json
{"mcpServers":{"memory":{"type":"http","url":"${env:SURREAL_MEMORY_URL}/mcp","headers":{"Authorization":"Bearer ${env:SURREAL_MEMORY_API_KEY}"}}}}
```

工具包括 schemas、remember、recall、context、reflect、forget、upload、inspect。先 POST /scopes 提交 {"path":"org/team"}，写入带 scopes，读取带 lens。范围仅作分区内过滤，不能用于隔离互不信任的用户。文件通过 multipart 或 MCP bytes_base64 上传，支持 UTF-8 文本、HTML、PDF 文本层、DOCX、PPTX、ODT，最大 8 MiB。轮询 GET /documents/{id} 或 inspect 的 document: 加返回的 id，状态为 queued、ready 或 failed。失败可 PUT 替换。无 OCR。

## 数据库和模型

开箱使用 SQLite。若需 SurrealDB 图查询，先在持久化的专用 4.x 实例执行 [schema.surql](schema.surql)，再填写 .env 的 SURREALDB_URL、SURREALDB_USER、SURREALDB_PASS、SURREALDB_NS 和 SURREALDB_DB，重建服务。URL 为容器可访问的 HTTP 根地址。不要把内存实例当作长期存储。配置 SURREALDB_URL 后，SurrealDB 统一保存账号、凭证、授权、会话、记忆分区和图投影，服务运行不再读写 SQLite。浏览器密钥解密仍需卷中的 memory.db.fernet。升级前按下方迁移说明处理原有账号。可信管理员可用 schema 末尾的查询遍历关系。直接访问数据库可看到所有用户和历史值。检索在应用内执行，单分区整体读取和写回，大文件与大量记录会受到数据库请求大小及内存限制，建议单副本运行。并发版本冲突返回 409，重新读取后重试。

### Docker 模型配置

启动、手工写入（`infer: none`）、读取、搜索和文档分块均可离线运行。以下为 Compose 配置示例，合并到现有 memory 服务。仓库的 Compose 已透传这些变量，也可直接在运行环境中设置。示例地址和模型名需替换，密钥由部署环境注入。

```yaml
services:
  memory:
    environment:
      - MEMORY_MODEL_URL=https://gateway.example.com/v1
      - MEMORY_MODEL_KEY
      - MEMORY_MODEL=chat-example
      - MEMORY_EMBED_MODEL=embedding-example
      - MEMORY_EMBED_URL=https://embed.example.com/v1
      - MEMORY_EMBED_KEY
```

v0.3.0 默认离线，支持中英文规则抽取、精确去重、BM25 与关系查询。可独立启用聊天模型和嵌入模型。原文与任务先提交，模型失败仍可检索。模型密钥仅在同一地址下兼容继承。参阅[四种配置与历史授权](docs/models.md)、[结构化 MCP 与来源](docs/graph.md)和[存储升级](docs/local-validation.md)。MEMORY_JUDGE_PATTERN 仍用于单条文本审核。

### 升级到 v0.3.0

先备份数据卷和数据库。使用 Supabase 会话认证时先审查和部署[配套 SQL](supabase/migrations/20270101112331_memory_schemas.sql)。本项目只在本地验证了迁移。以下命令适用于已配置的 Compose 实例，沿用原项目目录和数据卷。

```sh
export OCM_IMAGE=ghcr.io/open-context-memory/open-context-memory:v0.3.0
docker compose -f docker-compose.yml pull memory
docker compose -f docker-compose.yml up -d memory
docker compose -f docker-compose.yml exec -e OCM_TOKEN memory ocm --context quickstart status
```

最后一条命令需要在本地安全设置 OCM_TOKEN，并将 quickstart 换成实际上下文。历史补全会外发资料，只有在同意发送到对应端点后才执行 enrich。

## 兼容范围和验证

| 范围 | 实现与差异 |
|---|---|
| 记忆与检索 | 支持 facts、批量、会话、query、context、chat、lookup、实体历史和邻域。评分和冲突规则独立实现，未复现四层路由、完整时态和推理策略。SSE 在生成完成后分帧。 |
| 文档 | 异步分块、抽取、关键词、原文、查询和替换。关键词使用文本匹配，hybrid_graph 回退到 hybrid。队列按用户轮询，单进程串行处理。 |
| 维护 | 支持追踪、审核、遗忘、过期和衰减等操作。审计仅覆盖部分成功请求。清除按词匹配并清空该分区追踪，不保证清除所有语义相关数据及备份。先用 dryRun。 |
| 权限 | 用户分区、三档角色与 OAuth/API Key 权限。未实现跨主体委托、任意路径授权、Cloud 控制台或 gRPC。按路径的细粒度授权会拒绝。幂等缓存针对数据接口，密钥管理除外，删除时会失效。 |
| 测试边界 | 覆盖本地 HTTP、MCP、官方 Python SDK 常用操作和 SurrealDB 存储。未验证在线模型、全部官方客户端及逐字段一致性。 |

```bash
uv sync --frozen
uv run pytest -q
uv run --with 'surrealdb[memory]' python sdk_smoke.py
```

SurrealDB 测试需独立空测试库，先执行 schema.surql 并导出 TEST_SURREALDB_URL 和 SURREALDB_USER、SURREALDB_PASS。测试会写入随机隔离分区。无 Docker 时可用 uv run python auth.py create alice my_project laptop 和 uv run uvicorn service:app --port 18120，本地默认文件为 memory.db。

## OAuth 授权与撤销

在「访问管理」中切换 API 密钥和已授权应用。浏览器账号使用 default Context。轮换密钥时可更改权限。应用只能收窄已获权限，增加权限需重新走授权流程。撤销应用后其旧访问令牌和刷新令牌无法发起新请求，独立 API Key 不受影响。同一账号对同一客户端和资源再次同意会覆盖原授权。

- 默认服务来源为 `http://127.0.0.1:18120`。外部部署设置 `OCM_PUBLIC_URL=https://memory.example.org`，不带路径，同时设置 `MEMORY_SECURE_COOKIE=1`。使用 HTTPS 代理，转发 /.well-known/、/oauth/、/account/、/ui/、/、/device、/mcp 和 /api/v1/，并限制注册、申请设备码和验证短码的请求速率。Codex 的 MCP 地址须为该来源加 /mcp，主机和端口保持一致。
- 支持公共客户端动态注册 POST /oauth/register，提供 client_name、redirect_uris 和 token_endpoint_auth_method=none。回调地址须为 HTTPS 或回环 HTTP。应用名称由客户端声明，授权前核对回调地址。注册无端口的 HTTP 回环 IP 时允许登录时指定端口，换码仍须使用授权时的完整回调地址。
- 从 /.well-known/oauth-authorization-server 发现端点。授权码流程使用 S256 PKCE 和一次性 state。请求授权、换码和刷新时使用同一个 resource（服务来源加 /mcp 或 /api/v1）。授权码有效 90 秒，访问令牌最长一小时，授权最长 30 天，刷新时替换令牌。授权和令牌不跨资源通用。
- [设备授权](docs/spec_codex_oauth.md) 另用无回调的公共客户端，注册时提交 `grant_types=["urn:ietf:params:oauth:grant-type:device_code","refresh_token"]`。向元数据中的 `device_authorization_endpoint` 提交表单 `client_id`、`scope` 和 `resource`（仅 /mcp），按返回的 `interval` 轮询令牌端点，提交 `grant_type`、`client_id`、`device_code` 和同一 `resource`。收到 `slow_down` 后每次轮询间隔增加 5 秒。已有 SurrealDB 实例升级时先在对应命名空间和数据库执行 [schema.surql](schema.surql) 末尾新增的设备表与索引语句。SQLite 自动建表。
- memory:read 必选，memory:write 用于写入、上传和持久化反思，memory:forget 用于遗忘和删除。管理权限不能通过 OAuth 获取。API Key 与 OAuth 共用权限检查，API Key 可通过 POST /keys 的 scopes 数组进一步限定。

## 从 SQLite 迁移到独立 SurrealDB 4.x

先停止所有写入并备份。准备空的目标库，执行 schema.surql。配置 SURREALDB_URL、SURREALDB_USER、SURREALDB_PASS、SURREALDB_NS、SURREALDB_DB 到进程环境，确保原密钥文件位于 MEMORY_DB 对应路径加 .fernet 的位置。以下命令在项目目录执行，按实际路径替换。

```sh
export MEMORY_DB=/data/memory.db
uv run python migration.py --source "$MEMORY_DB"
uv run python migration.py --source "$MEMORY_DB" --apply
```

预检只统计来源。应用时检查空目标、校验浏览器解密密钥，并读回比对。迁移期间勿启动服务，失败使用新的空目标重试。重启时保留同一套环境变量与解密密钥。回滚时停服，取消 SURREALDB_URL，再恢复原 SQLite 备份。切换后新增的写入需另行保留。若之前已经将记忆放在 SurrealDB 而身份仍在 SQLite，请先在隔离库验证并分别迁移，工具不合并已有目标。结构依据见 [设计说明](spec_agent_memory.md)。

### 模型抽取容错

系统从模型输出中识别唯一的 triples 数组，允许前后说明、Markdown 围栏、字符串中的换行和多余尾逗号。Pydantic 校验实体、属性、动作、关系、分类和时间。若输出截断、含多个候选或校验失败，重新发送原文及简短的格式错误提示。MEMORY_EXTRACTION_RETRIES 默认 1，范围 0 至 2，按每次抽取计算。重试可能增加模型费用和延迟。网络故障和调用方直接传入的 triples 不触发格式重试。格式重试耗尽后由持久任务按配置重试，最终失败可在 status 查看，日志仅记录尝试次数。有效的空数组仍沿用原文保存逻辑。

### 可选的 Supabase 存储

Docker 使用 Supabase 用户会话时设置 OCM_SUPABASE_MODE=native-auth、OCM_SUPABASE_URL 和 OCM_SUPABASE_PUBLISHABLE_KEY。参见[中文启动、同步与隔离说明](docs/spec_supabase.md)。默认存储不变。
