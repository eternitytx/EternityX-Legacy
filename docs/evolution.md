# EternityX 私人记忆演化

## 接入

在笔记、成员、项目档案表创建后执行一次 `db.executescript(evolution.SCHEMA)`。新增表为 `evolution_life`、`evolution_edges`、`evolution_events`。删除成员会清理这一空间内该成员的演化数据。演化操作不修改 notes、revisions、原始关联、向量、项目证据或确认状态。三张表保存作用域、修订引用、策略、规则说明与时间，不复制正文、查询、证据原文或凭据。

由总线鉴权并传入已有事务、sqlite3.Row 和服务端 actor。读请求用同一读快照，写请求用 `store.db(True)`。模块不会提交、联网、调用模型或启动调度器。actor 必须是本人私人 Studio 身份，带会话 id 时额外复查该会话与成员资格。无会话 id 的后台调用必须由受信任的调度器在验证授权后构造，严禁从请求体构造 actor。

```python
with store.db(True) as db:
    report = evolution.handle(db, actor, {"op": "evolution.scan"})
```

本地接口为 `POST /v1/studio/caretaker`，网页为 `POST /studio/caretaker`。所有参数平铺，拒绝额外字段。权限失败抛 PermissionError，参数错误、过期引用、无效裁决或不安全撤销抛 ValueError。总线应回滚失败事务。

| op | 其他参数 | 返回 |
| --- | --- | --- |
| evolution.overview | 无 | 当前视图，只读 |
| evolution.scan | 无 | 更新分层、时间状态、关系索引后返回视图。无变化时不重复写入 |
| evolution.layer | id、revision、layer | 本人指定当前版本层级，返回视图和 action |
| evolution.resolve | id、winner | id 是冲突 ID，winner 是两端之一的笔记 ID。仅在本人确认后调用，返回视图和 action |
| evolution.undo | id | id 是历史事件 ID 或上次返回的 action，返回撤销后的视图 |
| evolution.impact | id | id 是笔记 ID，返回直接关联及反向影响路径，只读 |

```js
const run = body => api("studio/caretaker", body)
const view = await run({op:"evolution.overview"})
const scanned = await run({op:"evolution.scan"})
// 以下调用分别绑定本人实际选择的笔记、冲突和历史事件。
const impact = await run({op:"evolution.impact", id:note.id})
const changed = await run({op:"evolution.layer", id:note.id, revision:note.revision, layer:"L1"})
await run({op:"evolution.undo", id:changed.action})
const resolved = await run({op:"evolution.resolve", id:conflict.id, winner:chosenNote.id})
await run({op:"evolution.undo", id:resolved.action})
```

## 视图与时间

- items 每项有 id、revision、layer、state、protected、reason、manual、updated、starts_at、expires_at、stage、certainty。被替代条目另有 successor。只返回当前本人、空间、active、private 且通过敏感凭据检查的修订。标题、正文由管理页已有授权状态按 id 和 revision 对应，不按标题猜测。
- edges 每项有 id、source、source_revision、target、target_revision、kind、status、trust、evidence、discovered。evidence 是规则依据，具体原文在两端的对应修订中。discovered 为本次关系首次入索引的 UTC 时间，尚未扫描时可为空。关系被移出索引后重新发现会获得新时间。
- conflicts 每项有 id、left、right、reason。id 绑定两端 ID、修订号和冲突类型。history 倒序列出 id、op、note、revision、peer、peer_revision、at、undone、current、can_undo。层级变更还含 before 和 after。peer 是裁决胜方。历史受当前可见性限制，改稿后旧事件仅供查阅。只展示 can_undo 为真的撤销按钮。
- impact 返回 id、edges 和 impacts。每项影响有 id、via、edge、depth、needs_review。按指向该记录的边反向遍历并去环。只要路径含推断就标记待核对，有明确路径时优先明确路径。冲突边按 ID 排列，不代表因果或胜负。

## 自动规则与保护

| 层级 | 归类依据 | 默认检索权重 |
| --- | --- | --- |
| L0 | 明确本人身份表述，或本人手动锁定 | 1.2 |
| L1 | 决定、长期偏好、经验，或近期多日检索使用 | 1.1 |
| L2 | 项目档案、一般事实 | 1.0 |
| L3 | 临时事项、短期事件，默认 30 天 | 0.9 |
| L4 | 本次会话等情景，默认 3 天 | 0.75 |

身份、明确决定和本人确认的档案不自动过期或降权。L0 不参与推断裁决。本人手动设为 L0 后通过撤销该次操作解除。受保护的决定和确认档案不能改为 L3 或 L4。测试、决定、发布、验收等阶段从对应修订读取，不推导阶段进度。关键词归类是保守的本地启发式，可由本人调整。

按本版 updated 计算默认期限。明确的“生效日期：2026-12-17”“有效至 2026-12-18”按上海日期从当天零时起至结束日次日零时前生效。状态 pending 和 expired 权重均为 0。未扫描的新修订只在视图里预演，首次入库和改稿后应尽快调 scan。入索引后的时间边界在检索和视图读取时即时计算，下一次 scan 落历史。只认明确日期，未推断口语相对日期。

scan 检查近 30 天最多 2000 条本人检索的命中引用，同版 L2 在至少三个不同上海日期出现且无到期限制可升 L1。命中只影响排名，不充当事实依据。使用信号消退后恢复基础层级。L2 满 90 天未更新且窗口内无命中，转为 demoted 的 L3，权重 0.6，不因降权自动删除。手动指定层级锁定自动调级，短期层仍有期限。自动变更按历史逐项撤销，恢复原策略并标 hold，避免下一次扫描立即重做。重新指定层级或新修订可重新计算。

## 关系与冲突

- explicit / recorded 表示原始 related 引用。inferred / unverified 包括正文明确提及同范围唯一《标题》的 depends_on、based_on、cites、verifies、possible_replacement，以及 duplicate、same_evidence、stage_context、agrees、conflict。推断不会写回原笔记、自动确认为事实或进入普通邻居扩展。
- 只比较相同主题、精确分支内的可见记录，普通笔记只与普通笔记比较。冲突需同阶段、同主体、同属性的断言值不同，或启用与禁用等明确对立。跳过问句、假设、提案、敏感材料、L0 和多值歧义。相似度、标题相同或提及“替代”均不足以停用笔记。按每个属性的当前代表记录比较，避免全量两两配对。对复杂自然语言不保证检出。
- resolve 由本人确认整条记录的取舍。只对当前冲突有效，生成 confirmed / owner 的 supersedes 边，从胜方指向旧版。旧版 state 为 superseded，权重 0。A 被 B 替代、B 再被 C 替代时，先撤销 C 的裁决才能撤销 B 的裁决。任一端被改稿、移走或失去授权，旧裁决不再作用于检索，需按当前版本重新核对。不会自动迁移裁决或覆盖新修订。

## 检索侧

`evolution.hints(db, actor)` 返回私有可见笔记 ID 到浮点权重的映射。缺项按 1.0 处理，0.0 必须在普通搜索、问答及后备召回中排除。调用方继续执行原有可见性、敏感材料与本地限制。映射不能作为授权依据。

`evolution.neighbors(db, actor, ids)` 返回已扫描明确关联的双向一跳邻居 ID，去重、剔除输入集合，复查两端原修订和当前有效性。新修订需要重新扫描。两个辅助函数仅接受服务端已认证的私人读写或 Studio 身份，无私人权限时分别返回空字典和空列表。建议在同一数据库读快照中调用。

## 历史资料的同一专题线索

原有 `evolution.overview` 和 `evolution.scan` 的 edges 增加 `kind="same_topic"`。建议界面显示「同一专题 · 待核对」。status 固定为 inferred，trust 固定为 unverified。evidence 解释匹配的是复合名称或产品型号、中文专题短语，还是同时有项目语境的名称。只有两端修订引用和规则说明进入演化索引，不保存命中的词、标题或正文。

- 仅从标题提取名称，按 Unicode NFKC 和拉丁字母大小写归一。如“青枫排班系统导入”和“青枫排班冲突复核”可成为候选。“项目计划”“系统维护”、日期、构建号及常用平台名本身不构成关联。较弱的单词需同时具备项目语境，匹配超过 20 条时跳过。
- 要求同空间、本人、同主题和精确分支。无档案时只与同为普通笔记的记录比较。标题或正文明确提到分支时进一步分组，与档案分支不一致或涉及多个分支则跳过。识别形式含“分支：dev”“main 分支”“feature/name”等。分支名区分大小写。
- 跳过 L0、身份与人员归属线索、实体、偏好、受保护的敏感材料及未生效、过期、已替代记录。专题相同不证明作者、工作归属、事实相同或阶段进展。
- 按线索强度、稀有度优先，在同一线索内只比较更新时间相邻的记录。每个节点最多参与 3 条同专题边，已有其他直接关系的记录对不重复添加。方向仅为展示排序，不表示依赖。
- 同专题候选只出现在图谱和 impact 的直接 edges。不会沿该边计算 impacts，不会扩展 neighbors、影响检索权重、生成冲突、触发替代或修改原始关联。通用标题或缺乏可区分名称时允许没有线索。
