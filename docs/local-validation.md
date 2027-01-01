# v0.2.0 存储升级与本地验证

升级前先备份存储。SQLite、SurrealDB 及本地 Supabase 快照继续使用原有分区 JSON。旧分区可缺少 `vectors` 和 `enrichment`，无需离线改写。Supabase 原生记录继续按分区版本提交，新增的两个集合都是键为字符串、值为对象的映射。旧客户端若会重建整个分区，应先停止写入，避免丢弃新增集合。

使用 Supabase 会话认证时，管理员应在切换服务版本前审查并部署 [20261231204833_enrichment_maps.sql](../supabase/migrations/20261231204833_enrichment_maps.sql)。旧版 `memory_commit` 会拒绝新集合。迁移仅替换该函数，扩展集合白名单与映射判定，沿用租户检查、记录校验、写入上限及版本比较，不重写表数据。服务启动不会自动安装 SQL。此版本的迁移只在本机验证，未操作托管实例。

## 复现

使用干净工作树、专用测试卷及合成账户。参考 [Supabase 本机启动说明](spec_supabase.md) 安装 CLI 3.8.0、Docker 和 uv，确保 CLI 在 PATH 中，并且本机没有其他名为 `ocm-local-dev` 的项目。以下命令仅供本地隔离环境使用。测试会开启本地兼容模式并在本地卷中留下合成数据。

```sh
(
set -eu
test "$(supabase --version)" = 3.8.0
docker network inspect ocm-loopback >/dev/null 2>&1 || docker network create -o com.docker.network.bridge.host_binding_ipv4=127.0.0.1 ocm-loopback
test "$(docker network inspect -f '{{index .Options "com.docker.network.bridge.host_binding_ipv4"}}' ocm-loopback)" = 127.0.0.1
supabase start --network-id ocm-loopback -x studio,imgproxy,logflare,vector,realtime,storage-api,edge-runtime,mailpit,postgres-meta,supavisor >/dev/null
trap 'supabase stop' EXIT
test "$(docker port supabase_kong_ocm-local-dev 8000/tcp)" = 127.0.0.1:54321
test "$(docker port supabase_db_ocm-local-dev 5432/tcp)" = 127.0.0.1:54322
supabase migration up
env -i HOME="$HOME" PATH="$PATH" TEST_LOCAL_SUPABASE=1 uv run --frozen pytest -q test_legacy_upgrade.py test_supabase.py test_supabase_auth.py test_schema_supabase.py --tb=no
)
```

升级验证时，先用旧版迁移启动本地栈并写入合成记录，再引入新迁移并运行 `supabase migration up`。分别比对 `memory_versions.revision` 与 `memory_records` 的位置和内容。本次基线为 `f059e27`，迁移前后的测试分区均为第 17 版，列表标记与中文记录保持原位。回归测试还验证了旧版会话和原文检索、新集合的写入与删除、错误值拒绝、跨用户和空间隔离、并发版本冲突及会话撤销。

## v0.3.0 自定义模板

内置模板以代码提供，模板记录仍使用 rows。自定义定义随 schemas 映射按用户和 Context 持久化。SQLite、SurrealDB 和快照模式沿用原分区。Supabase 原生会话部署请先备份，按时间顺序执行缺失的迁移，最后审查并应用 [memory_schemas](../supabase/migrations/20270101112331_memory_schemas.sql)。该函数仅增加 schemas 集合及映射判定。升级后不要混用会丢弃未知集合的旧写入器。回退时恢复配套数据库和密钥备份。
