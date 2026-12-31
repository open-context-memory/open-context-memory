# MCP 结构化记忆与证据

在 MCP 的 `remember` 中传入以下参数，即可离线写入两个实体、一项属性和一条有向关系。

```json
{
  "source": "meeting-12",
  "entities": [
    {"type": "person", "id": "p17", "name": "Ada", "aliases": ["小艾"], "attributes": {"role": "CTO"}},
    {"type": "org", "id": "org9", "name": "Acme"}
  ],
  "relations": [{"from": "p17", "label": "works_at", "to": "org9"}]
}
```

- `id` 指定同一类型下的稳定身份。示例的实体引用为 `person/p17`。省略时使用名称，忽略大小写，空格转换为下划线。类型、名称、别名和 ID 不得包含斜杠。两位同名人物应分别指定不同 ID。
- 关系端点可用本次请求中的 ID、唯一名称、唯一别名，或完整对象（含 `type` 和 `name`，可选 `id` 和 `aliases`）。字符串优先按 ID 匹配。跨请求引用时传完整对象。无法确定端点时请求失败，避免误连。
- 别名只在相同作用域和类型内参与写入匹配。结构化写入遇到多个候选时，使用显式 ID 重试。自动抽取遇到歧义时保留原文，跳过无法确认的事实。
- `source` 是调用方提供的来源描述，保存在 `source.reference`。服务保留生成的 `source.kind` 和 `source.id`，用于识别原始会话轮次。不要在来源中放凭据。

继续使用旧接口时，`remember` 和 REST `POST /facts` 都接受以下输入。结构化 MCP 参数在进入写入服务前会转换为同样的 triples。纯文本、实体图和 triples 每次选一种。

```json
{
  "infer": "triples",
  "source": "meeting-13",
  "triples": [{"entity": {"type": "person", "name": "小艾"}, "key": "role", "value": "CEO"}]
}
```

使用 `inspect` 的 `{"ref":"entity:person/p17"}` 查看最新属性和关系。也可传入 `lens` 缩小范围。REST `POST /lookup` 接受 `{"query":"Ada"}`，返回候选引用。若 `resolution.ambiguous` 为真，传 `subject` 指定引用。使用 `GET /entities/person/p17/history/role` 查看属性历史。以上 REST 路径相对于当前上下文的 API 前缀。

属性更新通过 `supersedes` 指向上一条记录。同一观测时刻出现不同值时，服务另外保存 `uncertainty` 和冲突双方的记录 ID。用 `GET /uncertainty` 查询，向 `POST /uncertainty/{id}/resolve` 提交 `{"acceptedValue":"CEO","note":"meeting-14"}` 可写入带冲突引用的裁定。

## 总结和整合

- `reflect` 的 `{"query":"Ada"}` 返回总结和有序的 `evidence`。标记 `[S1]` 对应首项。设置 `persist: true` 可保存总结，证据需来自同一作用域。
- `reflect` 的 `{"operation":"consolidate"}` 预览整合。系统将相同主体、作用域和标签下的属性、关系与动作分组，至少两条证据才生成结果。添加 `"persist": true` 保存，返回 `decisions[].id` 和 `source.evidence`。相同来源的整合不重复写入。
- 未配置聊天模型、证据未获当前端点授权或模型服务异常时，返回带编号的原文摘录。总结和整合保留原始事实。执行遗忘时会沿证据引用删除相关派生结果。
