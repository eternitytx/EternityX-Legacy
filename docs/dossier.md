# 项目档案 v1

空间由现有凭证的 project 决定。topic 是空间里由用户指定的项目或主题，不能授予权限。先支持本人私有的结构化档案，防止证据随笔记公开。旧版笔记继续工作，不从 active、作者或标题推断项目进度。

POST /v1/memories 可选 record 对象。title、body、kind 等沿用现有规则。每条记录表示一个时间点的陈述，不把提交当作测试或发布。不可提交密钥、原始聊天、文件内容和含身份的路径，证据使用简短可核对的描述。示例为合成数据。

```json
{"title":"排班冲突检查","body":"已通过隔离测试，尚无发布记录。","kind":"event","scope":"private","event_id":"sample-42","record":{"topic":"青枫","stage":"tested","evidence":"集成测试 run-42 通过","branch":"feature/check","certainty":"reported"}}
```

- topic 必填，1–80 字。stage 取 unknown（默认）、proposed、decided、implemented、tested、released、accepted。除 unknown 和 proposed 外必须填写 evidence（最长 300 字）。branch 可空，最长 120 字。
- certainty 取 reported（默认，自述）或 confirmed（仅 Studio 用户人工确认，必须有证据）。证据文本不会触发任何执行或外部读取。服务不自动核实结论。
- 同一内容改稿时须重新提交 record；未填写则新版本没有项目元数据，不继承历史确认。旧版客户端仍可写普通笔记。带 record 的记录禁止直接共享。历史元数据与笔记修订一起保存。
- GET /v1/dossier 返回 {"version":1,"items":[...]}。Studio 用 api("studio/dossier")，本地为 /v1/studio/dossier，网页为 /studio/dossier。仅返回当前凭证空间、当前本人、有私人权限的当前 active 修订且有 record 的条目。无私人授权返回空列表。每个 item 是现有公开笔记字段加 record（上述五个字段均返回），按 updated、id 倒序。无证据的阶段在界面显示为未知，不从相邻阶段推断。
- Python 内部使用 dossier.current(store, actor) 得到相同结构。记录来自 store.save(actor, payload)，不能依据请求体指定身份。此接口不会自动读取会话。
