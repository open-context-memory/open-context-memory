# 可选的 Supabase 记忆存储

保留 SQLite 和 SurrealDB 的选择逻辑。显式设置 OCM_SUPABASE_URL 时，使用 Supabase 作为记忆的唯一数据源。账户、密钥、OAuth 和队列调度仍按原部署管理。多实例必须共用同一身份来源。切换后不会复制历史数据。

REST、MCP、浏览器和后台任务均通过 store.partition 读写。每次请求加载已提交快照，变更时按版本条件提交，默认快照模式的同步粒度为整个用户与上下文分区。不提供离线合并。并发插入或版本过期返回 409，调用方重读重试。网络故障返回 503，禁止回退。写入超时可复用原幂等键，沿用 dispatch 的 24 小时缓存和失效规则。

仅在 snapshot 和 native 兼容模式下，服务端从已验证的内部身份和上下文计算分区哈希，使用独立本机栈的 JWT 签名密钥签发短期 authenticated 令牌。RLS 只接受带匹配分区声明的令牌。客户端不能指定声明。签名密钥拥有全栈权限，只能由可信服务保管。禁止使用共享或生产项目。

保留 engine.forget 的软删除标记和 purge 语义。清空后仍保留分区版本，防止旧写入复活数据。快照替换不承诺清理数据库历史或备份。

## 本地启动与验证

在仓库根目录运行。使用 Python 3.12、uv、Docker 和 [Supabase CLI](https://supabase.com/docs/reference/cli/introduction) 3.8.0。当前工作树额外安装的 CLI 位于 .venv/cli，其他工作树请独立安装。仅在可信隔离网络中使用合成数据，下列专用 Docker 网络将 54321、54322 限制在回环接口，开发凭据不能用于保护真实记忆。

```sh
uv sync --frozen
export PATH="$PWD/.venv/cli:$PATH"
supabase --version
docker network inspect ocm-loopback >/dev/null 2>&1 || docker network create -o com.docker.network.bridge.host_binding_ipv4=127.0.0.1 ocm-loopback
test "$(docker network inspect -f '{{index .Options "com.docker.network.bridge.host_binding_ipv4"}}' ocm-loopback)" = 127.0.0.1 || exit 1
supabase start --network-id ocm-loopback -x studio,imgproxy,logflare,vector,realtime,storage-api,edge-runtime,mailpit,postgres-meta,supavisor >/dev/null 2>&1
supabase migration up
TEST_LOCAL_SUPABASE=1 uv run --frozen pytest -q --tb=no
OCM_SUPABASE_MODE=native MEMORY_DB="$PWD/.venv/local-auth.db" uv run --frozen python supabase_local.py
```

首次启动会应用已提交的迁移。访问 http://127.0.0.1:18120/api/v1/health 检查服务，账户和 MCP 授权沿用 README。停止应用后在同目录运行 `supabase stop` 保留本地数据。直接用原启动方式即可恢复原后端。

启动器在内存中解析本机 CLI status JSON，仅向当前进程提供 OCM_SUPABASE_URL、OCM_SUPABASE_ANON_KEY 和 OCM_SUPABASE_JWT_SECRET。不要输出 status、记录请求头或将密钥写入仓库。本机启动器仅支持 http://127.0.0.1:54321。读写采用现有 HTTPX 访问 PostgREST，参考 [Python 查询文档](https://supabase.com/docs/reference/python/select) 和 [RLS 文档](https://supabase.com/docs/guides/database/postgres/row-level-security)。

修改 supabase/schemas 后在本地运行 `supabase db schema declarative sync -f change_name --apply` 并审查迁移。原生表仅授权 authenticated 查询，写入统一调用 memory_commit。CLI 关联信息仅保存在本机忽略目录。关联不会启用远程存储。任何部署前需另行授权并核对云端基线、RLS 自动启用函数和可信令牌签发。

## 原生记录模式

通过 OCM_SUPABASE_MODE=native 显式选择。继续使用已验证用户和空间的联合哈希作 RLS 边界。memory_versions 仅保存版本，memory_records 按集合、记录键和顺序存储，集合标记保留空列表和空字典。分页查询当前分区，前后版本一致才交给现有引擎，搜索与授权沿用原逻辑。写入时单个事务按版本提交差异，删除后保留版本。无共享快照依赖，无本地记忆副本。身份管理沿用现有后端。

启动命令中去掉 OCM_SUPABASE_MODE 即恢复 Supabase 快照模式。两套表独立，切换不迁移数据。原生模式配置缺失、模式拼错或后端故障时请求返回 503。并发修改同一空间时返回 409，保留原幂等键重试。测试只在独立开发栈运行，测试会写入合成数据。

记录模式按用户和空间查询，每页 500 条。事实、文档、会话、追踪、判断、作用域与幂等项分别存储，会话内的轮次和文档内的分块随所属记录更新。为兼容现有引擎，每次仍会在进程内临时组装整个分区，语义搜索和排序由 Python 完成。适合小规模部署，尚无数据库端向量检索。记忆的身份及空间由联合声明 ocm_native 限制，快照声明不能读取原生表。

## Supabase Auth 会话模式设计

新增 native-auth 模式，REST 和 MCP 传递原始用户 access token。数据库从已验证的 auth.uid()、session_id 和管理员维护的空间成员表计算租户。空间选择请求头仅作选择器。RLS 与提交函数复用同一授权判断。无成员资格时拒绝，撤销会话立即失去记录访问权。用户令牌只在请求期间传递，不存储或刷新。旧模式继续保留独立租户键。

### 启动和验证用户会话

在隔离工作树根目录执行以下完整命令。CLI 3.8.0 的 migration up 默认仅针对本机，禁止加远程参数。测试会注册两个随机邮箱的本地用户，结束时移除测试成员资格，合成账户和数据保留在本地卷。

```sh
(
set -e
unset OCM_SUPABASE_MODE OCM_SUPABASE_URL OCM_SUPABASE_JWT_SECRET SURREALDB_URL TEST_SURREALDB_URL MEMORY_MODEL MEMORY_EMBED_MODEL
uv sync --frozen
export PATH="$PWD/.venv/cli:$PATH"
supabase --version
docker network inspect ocm-loopback >/dev/null 2>&1 || docker network create -o com.docker.network.bridge.host_binding_ipv4=127.0.0.1 ocm-loopback
test "$(docker network inspect -f '{{index .Options "com.docker.network.bridge.host_binding_ipv4"}}' ocm-loopback)" = 127.0.0.1 || exit 1
supabase start --network-id ocm-loopback -x studio,imgproxy,logflare,vector,realtime,storage-api,edge-runtime,mailpit,postgres-meta,supavisor >/dev/null 2>&1
test "$(docker port supabase_kong_ocm-local-dev 8000/tcp)" = 127.0.0.1:54321 &&
  test "$(docker port supabase_db_ocm-local-dev 5432/tcp)" = 127.0.0.1:54322 ||
  { supabase stop; exit 1; }
supabase migration up
TEST_LOCAL_SUPABASE=1 uv run --frozen pytest -q test_supabase_auth.py --tb=no
OCM_SUPABASE_MODE=native-auth uv run --frozen python supabase_local.py
)
```

另开终端运行 `curl -fsS http://127.0.0.1:18120/api/v1/health`。健康检查不验证权限，实库测试应通过且无跳过。按 Ctrl+C 停止应用，再在工作树根目录运行 `.venv/cli/supabase stop` 保留数据。不要在共享环境运行测试。

1. 客户端使用 Supabase Auth 登录，参考[用户会话](https://supabase.com/docs/guides/auth/sessions)。仅传递 access token，刷新由客户端负责。启动器在该模式只向服务注入 API 地址和 anon key，不需要签名密钥。
2. 本地管理员从可信用户目录核实 UUID，在本机数据库执行参数化 SQL `insert into public.memory_memberships(user_id, space) values ($1, $2) on conflict do nothing` 授权。空间名为 1 至 64 个英数字、下划线或短横线。删除对应成员行可撤权，不会删除记忆。同一空间的不同用户各自拥有独立数据。
3. REST 请求使用 `/api/v1/lab/me`、`/api/v1/lab/facts` 等路径，空间取自路径。MCP 使用 `/mcp`，通过 `X-OCM-Space: lab` 指定空间，缺省为 default。两者均使用 Bearer 用户令牌。直接 PostgREST 请求还需 apikey 和 X-OCM-Space。客户端不可自行授予成员资格。未登录或无效令牌返回 401，未授权空间或已注销会话返回 403 或 401，数据库 RLS 对越权查询返回空集。
4. 仅提供 REST 和 MCP 记忆读写及遗忘权限，禁用原网页、应用 OAuth 和密钥管理入口。文档在请求内处理，不使用持久化用户凭据的后台任务。与旧模式数据隔离，不自动导入历史记录。

### 写入权限和兼容边界

- authenticated 对 memory_records 和 memory_versions 仅有 SELECT 权限，RLS 限制读取范围。普通用户直接 POST、PATCH 或 DELETE 均被拒绝。memory_commit 采用 SECURITY DEFINER 和空搜索路径，在事务中从当前请求推导租户，先核对成员及会话，再以预期版本更新。相同版本并发提交仅一方成功，另一方收到 false，应用映射为 409。
- memory_tenant 使用调用者权限，不直接读取 auth.sessions。唯一涉及会话表的 memory_session_allowed 是无参数、空搜索路径的 SECURITY DEFINER 函数，只返回当前用户会话及空间是否匹配。未向 authenticated 授予会话表权限。两项特权函数仍由本机迁移角色持有。
- 兼容签发只接受无用户、无会话且发行者与模式匹配的短期令牌。ocm-local-native 使用 64 位十六进制租户，ocm-local-snapshot 仅访问快照，均无法作为 native-auth 用户会话。升级时同步更新服务和数据库，原有数据无需转换。开发栈密钥持有者仍具高权限，勿将开发栈暴露到外网。

### 部署前检查

- 另行批准目标与基线，检查现有函数、触发器及权限。核对 memory_memberships、memory_tenant()、memory_session_allowed()、memory_commit 以及原生与快照表策略。审计 SECURITY DEFINER 的所有者、空搜索路径及对 auth.sessions 的最小访问权限，确认目标版本具备所需字段。参考 [RLS 指南](https://supabase.com/docs/guides/database/postgres/row-level-security)。
- 远程部署需复核 HTTPS 来源白名单、公开 API key 配置、登录刷新、成员管理和用户删除后的数据清理。生产环境应保持本机兼容开关为空，并在入口限制请求体大小。当前 RPC 保证租户和版本一致性，有权限的成员仍能自行构造本人的记录内容。
- 在隔离环境复测失效会话、跨用户及空间隔离、并发、迁移与恢复。禁止上传本机测试数据和凭据。

## 托管项目预览（尚未部署）

仅 native-auth 允许精确来源 `https://<项目引用>.supabase.co`，项目引用为 20 位小写字母或数字。只允许可信管理员选择项目，错误的目标会收到用户令牌。拒绝 HTTP、其他主机、路径和尾斜杠。HTTPX 启用证书校验，禁用环境代理和重定向。托管传输仅做模拟测试。代码不会自行迁移或上传本地数据。

获批并完成数据库部署后，由可信运行环境设置以下变量。不要在日志中打印其值，不使用本机启动器连接托管项目。

| 变量 | 要求 |
| --- | --- |
| OCM_SUPABASE_MODE | native-auth |
| OCM_SUPABASE_URL | 上述精确 HTTPS 来源 |
| OCM_SUPABASE_PUBLISHABLE_KEY | 由项目管理方注入 sb_publishable_ 前缀的发布密钥 |

服务入口为 `uv run --frozen uvicorn service:app --host 127.0.0.1 --port 18120`。客户端须使用该项目的有效用户会话。托管模式无需 JWT 签名密钥或 service_role。禁止将托管变量用于本机测试。

### 权限与记录校验

- 新库 memory_local_compat 默认为空，快照和旧自签原生分支均不可用。只有本机兼容启动器会通过固定 Docker 容器启用此标记，标记会随卷保留。native-auth 不会启用它。禁止在托管库写入此表。
- 三个 RPC 均已撤销 PUBLIC、anon 和 service_role 的执行权。authenticated 可调用。memory_tenant 使用调用者权限，其余两个函数以所有者执行并固定空搜索路径。迁移角色仍有较高权限，上线前应审核函数所有者和受管 Auth 表访问。
- 单次提交限制 20,000 项变更和删除，序列化后的两数组合计最多 32 MiB。用户模式校验集合白名单、键、位置、容器标记、JSON 类型及重复变更。校验不覆盖每个领域字段或全部跨记录关系，仍需控制请求频率和大小。直接调用 RPC 也必须具备成员资格和匹配版本。
- 首次安装将 API 授权延后至第七个迁移，前六步均撤销 API 角色的表权限和函数执行权。不要把本机兼容标记、合成用户或记忆作为种子部署。

### Docker 启动

先在独立项目完成迁移并授予用户空间成员资格。由运行环境注入上表三个变量，在 docker-compose.yml 所在目录执行以下命令。显式指定文件可跳过源码目录的本地构建覆盖文件。

```sh
docker compose -f docker-compose.yml pull
docker compose -f docker-compose.yml up -d --wait
curl -fsS http://127.0.0.1:18120/api/v1/health
```

容器监听 8080。健康检查仅验证服务进程，另用用户 access token 请求对应空间的 GET /api/v1/<space>/me 核实授权。此模式仅开放 API 和 MCP，文档同步处理。容器内 127.0.0.1 仅指自身，本机 CLI 栈请按前文使用宿主机启动器。恢复默认部署时移除全部三个变量并重建容器，勿将变量留空。
