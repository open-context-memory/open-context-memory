# 模型配置与检索

不设置模型名即可离线使用。下表中的变量放在服务进程环境或 Compose 项目的本地配置中。两类服务分别兼容 OpenAI 的 Chat Completions 和 Embeddings 接口。

| 运行方式 | 配置示例 | 能力 |
| --- | --- | --- |
| 离线 | 两个模型名均留空 | 中英文规则、全文、词频余弦和关系召回 |
| 仅聊天模型 | `MEMORY_MODEL=chat-example` 和 `MEMORY_MODEL_URL=http://chat:8000/v1` | 抽取、回答和总结，搜索沿用本地算法 |
| 仅嵌入模型 | `MEMORY_EMBED_MODEL=embed-example` 和 `MEMORY_EMBED_URL=http://encoder:8001/v1` | 向量检索和语义去重，回答使用本地摘录 |
| 双模型 | 同时设置以上两组变量 | 两类增强独立运行，任一失败仍可使用本地检索 |

例如，在 Compose 项目内使用两个独立的服务时，可以在本地配置以下变量。替换示例地址和模型名，密钥通过部署环境注入，不要提交到 Git。容器中的 `127.0.0.1` 指向容器自身。

```dotenv
MEMORY_MODEL=chat-example
MEMORY_MODEL_URL=https://chat.example.com/v1
MEMORY_EMBED_MODEL=embedding-example
MEMORY_EMBED_URL=https://embed.example.com/v1
MEMORY_ENRICHMENT_MODE=auto
MEMORY_ENRICHMENT_ASYNC=true
MEMORY_ENRICHMENT_RETRY=2
MEMORY_RERANK=true
```

- 聊天端点优先使用 `MEMORY_MODEL_URL`，其次使用 `OPENAI_BASE_URL`。只提供 `OPENAI_API_KEY` 且没有配置地址时，默认地址为 `https://api.openai.com/v1`。未设置模型名不会自动启用服务。
- 嵌入端点优先使用 `MEMORY_EMBED_URL`，未设置时沿用聊天端点，兼容旧的单地址配置。
- 聊天密钥使用 `MEMORY_MODEL_KEY`，嵌入密钥使用 `MEMORY_EMBED_KEY`。嵌入端点与聊天端点相同时，缺少嵌入密钥可沿用聊天密钥。只有目标地址等于 OpenAI 地址时才可回退到 `OPENAI_API_KEY`。比较地址时忽略末尾斜杠，路径不同也视为不同端点。没有匹配的密钥就不发送 Authorization 头。
- `MEMORY_ENRICHMENT_MODE=offline` 禁用两类模型请求。配置变更后使用 `docker compose up -d --force-recreate memory` 重建服务容器，保留数据卷。

## 数据流与版本切换

写入时，已授权内容的向量按分区保存。查询只将问题发送给嵌入端点，在本地计算候选相似度。聊天和总结可能向聊天端点发送授权的证据文本。启用模型前请确认对应服务可以处理这些资料。

默认混合检索叠加 BM25、图关系和非负余弦相似度。向量缺失、维度变化或请求失败时使用本地词频余弦。设置 `MEMORY_RERANK=true` 可在本地按查询词覆盖率和完整短语匹配调整混合得分，无额外外发。相同范围、标签和角色下的同类原文片段，余弦相似度达到 0.985 时在混合或向量结果中合并展示，保留各条来源。查询指定 `includeDuplicates: true` 可以查看原始命中。

模型名和服务地址共同决定向量版本。切换后不会混用旧向量。若同一模型名被替换为新权重，请使用不同的模型名或版本别名。已授权给同一端点的资料可以自动重建。新增端点或旧数据缺少授权时，先用 `ocm status` 查看缺失项，再按需运行 `ocm enrich --embedding`、`ocm enrich --extract` 或 `ocm enrich --all` 授权并补全。密钥轮换不改变向量版本。

## 任务与运维

- `MEMORY_ENRICHMENT_MODE=auto` 默认允许发送新写入的原文及对应事实。`manual` 仅通过显式补全授权写入任务，查询仍可调用模型。`offline` 停用模型。
- `MEMORY_ENRICHMENT_ASYNC=true` 在后台处理。设为 false 时，普通写入在提交后等待本轮可执行任务，文档分块仍由原有队列处理。响应中的 extraction 是本地规则结果，模型补充可在后续查询看到。
- `MEMORY_ENRICHMENT_RETRY=2` 表示首次失败后最多重试两次，可取 0 至 10。失败退避按 2 的尝试次数次方秒计算。中断的任务在 300 秒租约到期后可重新领取。格式校验另受 MEMORY_EXTRACTION_RETRIES 控制。
- 服务按分区轮询，Supabase 会话认证只在有效用户会话请求中触发处理，凭据不会持久化。重启、令牌过期或重试等待后，下一次已认证的 POST 可继续执行。向量保存在分区中，检索为线性扫描，适合单副本部署。
- 在容器中执行 `ocm`，源码目录可执行 `uv run python ocm.py`。设置 OCM_TOKEN、OCM_CONTEXT 和 OCM_URL（默认 http://127.0.0.1:8080）。GET /status 返回当前模型版本摘要和 missing、queued、running、done、failed 数量。POST /enrich 接收 `{"kind":"embedding"}`、`{"kind":"extract"}` 或 `{"kind":"all"}`。补全需要读写权限，会授权当前上下文内对应的全部可处理历史内容，包括文档。已完成的同版本任务跳过，失败项可重新尝试。明确 infer=none 的新记录不会自动做事实抽取。
