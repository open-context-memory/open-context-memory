# Memory Schema · v0.3.0

已有客户端可以继续传入文本、实体图或 triples。无需定义模板即可使用内置分类。开发者需要确定性结果时，直接提交结构化数据。记录属于当前已认证用户和 Context，subject 仅表示描述对象，不能改变授权身份。下文的 REST 路径相对于 `/api/v1/{context_id}`。

## 从两条偏好开始

网页账号登录后，在记忆管理区域查看分类和待确认项。在支持 MCP 的客户端，先调用 `schemas` 发现模板，再分别调用两次 `remember`。下面每个 JSON 对象都是一次调用的 arguments，也可原样作为 REST `POST /facts` 的请求体。

```json
{"schema":"preference","subject":"person/self","data":{"domain":"communication","key":"language","value":"zh-CN"}}
```

```json
{"schema":"preference","subject":"person/self","data":{"domain":"communication","key":"style","value":"concise"}}
```

`recall` 或 `POST /query` 传 `{"schema":"preference"}` 可列出当前生效的两个维度。传 `{"schema":"preference","where":{"key":"style"}}` 可只取风格。相同维度的新值替代旧值，其他维度不变。请求可带 query 进行相关性检索。查看完整历史请用 `inspect` 并以返回的 `record:…` 整串作为 ref。

## 模板约定

所有模板共用主体和作用域。省略主体时使用 `person/self`。建议项目使用稳定引用如 `project/ocm`。注册作用域用 `POST /scopes`，写入使用 scopes，查询使用 lens。以下字段放在 data 内。

| 模板 | 字段 | 合并与保留 |
|---|---|---|
| profile 个人档案 | key、value | 同字段更新 |
| preference 偏好 | domain、key、value | 按领域和维度更新 |
| fact 事实 | key、value | 同一主体和范围内按 key 更新 |
| relationship 关系 | predicate、target | 对同一主体，谓词和目标相同的关系去重 |
| episode 事件 | event，可选 occurred_at | 追加，时间需带时区 |
| decision 决策 | topic、decision，可选 rationale、alternatives、status | 同主题保留变更历史 |
| instruction 指令 | key、rule | 只有网页用户确认后才能启用 |
| working_memory 工作记忆 | key、value | 默认自观察时间起 7 天有效 |

文本写入使用 `infer: full`，可带内置 schema 提示和 subject。规则只能识别有限表达，模型补全沿用原有端点授权策略。不能可靠识别的内容仍在原文中。用 `infer: preview` 检查候选，或用 `infer: none` 仅保存原文。结构化写入不需要抽取模型，已配置的向量任务仍可能运行。历史分区继续可读，不自动批量转换或将旧数据发到新端点。

文档上传可带 schemas 数组限定允许生成的内置模板，空数组关闭该文档的模板提取。原文、分块和兼容图谱处理不受此选项影响。文档候选需审核。低置信度（低于 0.75）、推断出的个人档案、偏好和决策进入待确认。操作同一属性时，时间一致但值不同或推断与现值冲突，会产生 conflict，旧值保持有效。来源文本与文档是证据，不能作为身份或执行权限。

## 按任务组装上下文

`context` 或 `POST /context` 示例：

```json
{"query":"添加 PostgreSQL 支持","subject":"project/ocm","purpose":"coding","token_budget":1800}
```

任务模式按优先级纳入个人档案、沟通及当前领域偏好、已批准指令和项目内容。项目的同维度设置优先。指定 lens 时，只有显式传 `include_defaults: true` 才会补入同一分区下 person/self 的无作用域档案、偏好和规则。使用非根作用域保存项目记录时，请相应指定 lens。只传 query 时沿用原有检索逻辑。输出中的 [S1] 对应 evidence 的第一项。预算范围为 1 至 100000，默认 3000。为支持离线和不同模型，以 UTF-8 字节数保守计费，超预算时整条省略，bytesUsed 提供实际字节数，并非特定模型的精确分词计数。

## 自定义与分享

将以下定义作为 JSON 文件分享。导出只包含模板定义。管理员 API Key 向 `POST /schemas` 发送 `{"definition": ...}`，或调用 MCP `schemas` 使用相同参数。网页也可以导入。不得在描述、枚举或模板示例中放密钥。

```json
{
  "name":"ticket",
  "version":1,
  "description":"跟踪工单进展",
  "fields":{
    "number":{"type":"string","required":true},
    "phase":{"type":"string","required":true,"enum":["open","closed"]}
  },
  "identity":["number"],
  "merge":"upsert",
  "priority":60,
  "confirmation":"never",
  "ttl_days":null
}
```

随后可写入 `{"schema":"ticket","subject":"project/ocm","data":{"number":"A-42","phase":"open"}}`。自定义模板使用结构化写入。支持 string、integer、number、boolean、array、object 和 any。merge 可选 upsert、set、append。identity 字段必须必填；set 同一身份出现不同内容需要确认。confirmation 可选 always、inferred、never。priority 为 0–100。每个分区最多 128 个自定义版本。同名同版本只可重复导入完全相同的定义。新版本不会改写旧数据，读取与编辑沿用记录原版本；新建默认使用最新定义，可通过 schema_version 指定版本。

## 接口与权限

| 路径 | 用法 |
|---|---|
| GET /schemas | 列出全部版本 |
| GET /schemas/{name}?version=1 | 获取单个定义。MCP 用 schemas 的 name、version 或 inspect 的 schema:name |
| POST /records | 提交 schema、subject 和 data，等效于结构化 POST /facts |
| GET /records | 可用 schema、subject、status、q、cursor、limit 筛选和翻页 |
| GET /records/{id} | 查看记录与同维度历史，id 包括 record: 前缀 |
| POST /records/{id} | action 为 edit（附完整 data）、disable、enable、approve 或 reject。编辑不能改变身份字段 |
| DELETE /records/{id} | 精确软删除，要求 memory:forget |
| POST /forget | 指定 record_id 或 schema 与 subject、where、query 之一，支持 dryRun。模板选择器不支持 purge |

模板安装要求管理权限或拥有写入权限的网页登录用户。审核普通候选可使用管理员密钥或网页。候选生成后若当前记录已变化，批准时会返回 409。重新核对历史后，可在请求中附上 expected_current_id 指定已核对的当前记录 ID，当前无记录时使用 null。指令始终需要网页登录用户确认，不能通过调用方自报来源或状态绕过。无网页会话的原生 Supabase Auth 部署不支持批准指令。停用或删除不会自动恢复已替代的旧值。删除模板记录会连带移除依赖该记录的派生结果，原始对话、文档与其他独立证据仍会保留，按需另行管理。`reflect` 及其整合模式支持 schema、subject、where 筛选。模板共享仅复制定义，不跨分区共享记忆。

## 对旧数据按需分类

管理员密钥可以向 `POST /records/backfill` 提交 `{"ids":["memory_chunk:…"]}` 预览旧记录，单次 1–50 个 ID。确认后再加 `"dryRun": false` 写入待审核候选。该流程只使用本地规则，支持原文、属性、关系、事件，保持旧记录和来源。不会重建已遗忘的同源候选。该入口独立于允许将旧资料发送到模型端点的 `/enrich`。
