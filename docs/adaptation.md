# 署名经验共享与检索策略实验

本页记录手动启用的排序实验。[Astra 每日检索优化](retrieval-optimization.md)单独授权和记账。启用手动策略后，自动策略暂停使用。

集成层安装 `adaptation.SCHEMA`，在已鉴权的私人 Studio 会话中调用 `adaptation.handle(db, actor, payload)`。数据库沿用 Store 的 Row 连接和事务，写操作使用 `store.db(True)`。身份只能从服务端会话取得。模块不提交事务、不请求模型。前端入口为 `api("studio/caretaker", payload)`。

## 请求速查

| op | 其余字段 | 成功结果 |
| --- | --- | --- |
| adaptation.overview | 无 | trials、policy、history、shares、grants、candidates、quality |
| adaptation.grant | id、revision、fingerprint 取自同一个 candidate，confirm 必须为 true | id 为授权 ID |
| adaptation.share | id 为授权 ID | id 为署名副本 ID |
| adaptation.revoke | id 为授权 ID | id，停用授权及已发布副本 |
| adaptation.withdraw | id 为副本 ID | id，撤回该副本并消费对应授权 |
| adaptation.evaluate | 无 | 实验报告，不启用 |
| adaptation.evaluate | id 为 ready 的实验 ID，confirm 必须为 true | id、state、semantic_weight |
| adaptation.rollback | id 为 policy.trial | id、state，恢复上一项或默认策略 |

`tick(db, actor)` 由集成层在私有管理事务内调度，返回 `{shared:[副本ID],trial:实验报告}`。自动发布逐项预授权的副本，并产生实验对照，授权和策略确认不能由后台代办。写操作若抛出异常，由调用方回滚。重复发布返回原副本，旧的授权请求在撤回后失效。

## 共享

`candidates[]` 只给本人，含 id、revision、fingerprint、title、body。后两项为将实际发布的内容。在确认前展示署名、目标空间、提炼内容、授权后可由后台自动发布的说明。示例请求如下。

```js
const call = (op, args = {}) => api("studio/caretaker", {op: "adaptation." + op, ...args})
const {id, revision, fingerprint} = candidate
const grant = await call("grant", {id, revision, fingerprint, confirm: true})
const copy = await call("share", {id: grant.id}) // 也可等待 tick
await call("withdraw", {id: copy.id})
```

- grants 仅本人可见，行含 id、note、revision、state、updated。状态为 pending、published、revoked、withdrawn 或 expired。
- shares 为当前空间可见的有效副本，每项为 id、author、title、body、created、mine。只对 mine 允许撤回。其他成员看不到私人记录定位、原始标题和正文、授权标识或客户端信息。
- 其他本地消费方可调用 `published(db, actor)`，支持有效成员的只读共享权限。按当前版本、权限、授权和指纹实时过滤。副本独立于 notes，普通笔记搜索不会自动包含这些卡片。需要在检索中呈现时直接读取此函数，不将副本再写回 notes。
- 仅提炼本人当前生效的普通私人 experience，排除项目档案、仅本地标记和敏感内容。封闭词表只接受明确的操作时点及步骤，例如「升级前先备份，再验证。」生成「升级前，先做好备份，再验证。」。姓名、自由文本参数、未识别步骤和否定句不填入模板。原文、向量索引与修订均不修改。
- 预授权绑定空间、作者、源 ID、修订和具体模板结果，不得授权整类或未来修订。原文变更、移除成员、标记仅本地均使旧副本不可用。撤回后再次共享必须重新预览并授权。已被他人另行复制的内容无法远程收回。

## 检索评估

`tune(db, actor)` 返回 `{semantic_weight:1.0, trial:null}` 或当前生效权重和实验 ID。检索层在原权限、事实阶段、质量门槛之后按 `lexical + semantic_weight * semantic` 重排，不得用权重放开访问范围或降低证据门槛。

`observe(db, actor, stats)` 在写事务中接收私人用户的可选 hits 整数、needs_review 布尔值、ms 数值，保留最近 512 次数值信号。quality 返回 samples、平均 hits、weak 比例、平均 ms。查询、正文、身份标签和任意额外字段不会入表。返回布尔值仅表示有无接收人工比较样本。以下格式仅供已核实本人实际选择的服务端调用，分值来自检索器，禁止直接透传模型或网页自报分值。

```python
observe(db, actor, {
    "reviewed": True,
    "preferred": {"id": first_id, "revision": 2, "lexical": .3, "semantic": .7},
    "alternative": {"id": second_id, "revision": 1, "lexical": .52, "semantic": .5},
})
```

1. 人工比较仅接收本人 Studio 对当前私人有效修订、不同 ID 的评分差。反向选择会替换旧判断。没有人工比较时，使用作者明确关联的普通笔记做本地代理实验。用来源标题向量查询关联目标与基线最强未关联竞争者，排除来源自身，同模型、同维度，最近最多取 192 条，复用已生成的向量。关联属于弱标签，不能代表用户满意度。
2. 样本按笔记 ID 哈希稳定分组，修订变化不换组。每次比较的查询、相关项和竞争项都必须在同一组，跨组比较直接丢弃。候选权重仅用训练组选择。复核组只评一次已选结果，绝不读取固定终评题库。每组至少 6 个不同查询或优选记录。比较指标为优选记录胜率，平局半分。
3. trials 最近 20 项。每项含 id、created、source（reviewed 或 links）、state、baseline、semantic_weight、train、holdout、train_before、train_after、before、after、regressions。before 和 after 是复核组胜率。训练组有提升、复核组至少提升 5 个百分点且没有单项退步才为 ready。其他结果为 insufficient 或 rejected。history 最近 50 项含 time、action、ref。
4. 明确确认后在当前事务重新取样、校验指纹和指标。过期拒绝。active 才影响 tune。rollback 仅针对当前实验，恢复上一个权重并标记 rolled_back，原确认不得重放。相同数据不会反复生成新实验。启用后持续观察真实反馈，代理指标不等同于端到端检索效果。

隔离测试执行 `python -B -m unittest discover -s tests -p test_adaptation.py`。使用临时目录、合成记录和向量，覆盖并发、权限、重放、保护标记、回退和复核退步。
