# Studio 私人候选复核与撤销

本地 Studio 使用 `/v1/studio/reviews`，网页 Studio 使用 `/studio/reviews`。下文用前端 `api("studio/reviews")` 的相对路径。需要有效的本人 Studio 私人权限，网页沿用同源、会话 Cookie 和 X-Recall-Session 检查。普通读写客户端不能处理候选。

## 查看

`GET studio/reviews` 返回 `{version:1, items, recent}`。version 是接口版本，刷新信号沿用 Studio version。

- items 按更新时间和 ID 降序列出本人当前空间的私人项目草稿。每项为 `{candidate, rule, matches}`，rule 是 conflict、duplicate 或 clear。matches 中每项为 `{note, rule, reason}`，只展示同主题、同分支、本人当前私人有效修订。匹配规则见[候选复核](review.md)。
- recent 从最近一次操作起最多列出 20 个可撤销结果，每项为 `{receipt, action, candidate, target}`。只有 replace 有 target，其余为 null。candidate、note、target 均为含 record 的当前 Studio 笔记，含修订号、原始来源标识及证据。
- 列表是只读快照，提交时服务端会在写事务内重新计算。字段错误返回 422，记录不可用、修订过期、匹配不满足操作条件或回执失效返回 409。收到 409 需重新取列表并人工核对，不要自动替换成最新修订号重试。

## 处理

`POST studio/reviews/resolve` 传入候选 id、revision 和 action。成功返回 `{version:1, receipt}`。

| action | 条件 | 结果 |
| --- | --- | --- |
| keep | 任一当前私人项目草稿 | 仅归档候选 |
| accept | 当前无匹配 | 候选私有生效 |
| replace | 唯一匹配是属性或标题冲突，且额外传入的 target_id、target_revision 与匹配一致 | 旧记录归档，候选私有生效 |

只有 replace 可以传目标字段。重复记录、多条匹配均不可直接替代。请求示例使用合成 ID。

```json
{"id":"11111111111111111111111111111111","revision":1,"action":"replace","target_id":"22222222222222222222222222222222","target_revision":4}
```

## 撤销

`POST studio/reviews/undo` 传入 `{"receipt":"33333333333333333333333333333333"}`。成功返回 `{"version":1,"undone":true}`。候选恢复为私人草稿，replace 的原记录恢复为私有生效。若排除候选后原记录仍与其他生效记录匹配，暂不提供该撤销，直接调用也返回 409。

处理及撤销均新增修订，保持原始客户端、来源、事件标识、证据与 certainty，事务内同时更新全文和向量索引。任何相关笔记出现新修订，旧回执即在同一事务内删除。重放已完成的处理或撤销返回 409。回执仅保存随机标识、归属、动作和涉及的笔记 ID 与修订号，不保存正文或凭证。

沿用 SQLite 快照版本 2。旧库首次打开时自动增加回执表、索引及失效触发器。新快照校验回执表行数，旧快照可直接恢复。恢复后必须重新取得 Studio 凭证。
