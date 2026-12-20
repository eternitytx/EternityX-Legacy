# 项目候选复核

有个人写权限的外部客户端可将同一份 [项目档案](dossier.md) 请求先发给 `POST /v1/classify`，再发给 `POST /v1/memories`。前者只读，后者在写事务中重新检查，以实际返回的 `review` 为准。两次请求之间若有人改稿或撤回，结果可能变化。普通笔记保持原有同标题检查和响应格式。Studio 人工编辑不受自动复核限制。

例如，青枫 main 分支的决定阶段已有「服务目前运行在甲主机」，换标题提交以下内容。

```json
{"title":"当前部署位置","body":"服务已改到乙主机","kind":"decision","event_id":"move-2","record":{"topic":"青枫","branch":"main","stage":"decided","evidence":"会议二"}}
```

预览响应示例如下。保存响应的顶层仍有新笔记的 id、revision、scope 和 status，另附相同结构的 review。

```json
{
  "scope":"private","suggested":"private","status":"draft",
  "rule":"conflict","reason":"与生效记录冲突，需私人复核。",
  "matches":[{"id":"sample-old","revision":2,"rule":"property_conflict","reason":"同一对象的部署属性值不同。"}]
}
```

按 id 和 revision 在 `GET /v1/dossier` 核对证据。只比对当前空间、本人、私有、生效且当前修订仍有 record 的条目，topic 和 branch 必须分别相同，空分支只匹配空分支。引用按更新时间和 ID 倒序返回，不复制正文、证据或历史版本，不持久化到关联字段。引用失效时重新预览。

- `duplicate` 表示同阶段正文经 Unicode NFKC、大小写折叠和连续空白压成单空格后完全相同。忽略标题、证据和类型，不做语义推断，也不删除标点。
- `property_conflict` 沿用属性检查。事实、决定或 decided 阶段的陈述可跨阶段检查同一对象的部署、存储、数据库、端口和负责人变更。仅覆盖部分中文肯定句，proposed 跳过属性检查。
- `title_conflict` 表示同阶段同标题异文。仅推进阶段不会因同标题或正文相同而待审。
- 有冲突时总规则为 `conflict`，只有重复时为 `duplicate`，均只新增私人草稿。未命中为 `dossier`，保留请求的 active 或 draft。不会自动覆盖、归档、共享或确认旧记录。
- 同一空间、本人、客户端和 event_id 重放时，`replay` 沿用原 ID 和当前状态，不新增修订。生效记录不和自身比对，草稿只重算当前可见依据，即使依据消失也不自动生效。事件已归档或标题、正文、项目元数据不一致时拒绝重放。

在 Studio 中处理候选、核对原记录或撤销本次操作，见[复核及撤销接口](studio-review-api.md)。
