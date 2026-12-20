# Studio 管家中心

两套布局都可以从侧栏的「管家中心」、问记忆与设置工作台或 `#desk` 打开。网页和本地 Studio 需要提供 `desk.js` 及 `desk.css` 静态资源。脚本在 app.js 前加载，登录成功后由 `window.recallDesk()` 打开。也可以传入下表中的页面名。

## 接口与联调

复用当前私人 Studio 会话，浏览器不指定用户或空间。除本地提问、旧工作台和原文刷新外，均使用 POST 本地 `/v1/studio/caretaker` 或网页 `/studio/caretaker`，请求体为平铺的 `{op,...fields}`。括号内列出附加字段。

| 页面 | 读取与操作 |
| --- | --- |
| home、events | overview 读取 worker、events、goals、automation。goal.add(text)、goal.finish(id) |
| jobs、access | overview 还读取 providers 及 clients 的 id、client、access、enabled。run、automation(enabled,cloud)、client.grant(id,enabled) |
| atlas | atlas.tree、atlas.preview、atlas.apply(fingerprint)、atlas.rename(id,name)、atlas.lock(id,locked)。先 atlas.undo(batch,preview=true) 再 atlas.undo(batch) |
| graph、conflicts、life | evolution.overview、evolution.scan、evolution.impact(id) 读取 impacts 的 id、via、depth、needs_review。evolution.layer(id,revision,layer)、evolution.resolve(id,winner)、evolution.undo(id) |
| policy | adaptation.overview 的 quality、trials、policy、history。adaptation.evaluate() 后可对 ready 实验调用 adaptation.evaluate(id,confirm=true)，用 adaptation.rollback(id) 回退当前策略 |
| share | adaptation.overview 的 candidates、grants、shares。展示候选标题和副本全文后，提交 adaptation.grant(id,revision,fingerprint,confirm=true)。adaptation.share(id) 和 adaptation.revoke(id) 使用授权编号，adaptation.withdraw(id) 使用本人共享副本编号 |
| stats | usage.report 的 rows 按 provider 筛选，显示 day、project、model、goal、calls、ok、inputs、outputs、missing、ms、cost。未提供费用时不估为零 |
| chat | overview 检查 automation.cloud。咨询用 consult(query,depth)，按 LocalAnswer 显示 answer、needs_review、sources、steps。普通查询走 api("ask")，自动档不传 depth |

本地后台与私人空间云端咨询独立设置。客户端咨询按具体凭证单独授权。默认问答和极速始终走本地，咨询需逐次确认。总开关不影响已有计划或手动预览。授权过的共享副本可能在后台或执行一次时发布。服务端须复核来源、权限和版本。

原文取自 Studio state。手动刷新同时读取最新 state，冲突双方任一修订不符时不提供选择按钮。操作后重读，失败时不自动重放写请求。切换页面、关闭中心或更换身份后不采用旧响应。缺少管家接口时可从对话页使用本地自动档。

计划与预算页使用 studio/agent 的 list、overview 和 settings。服务端提供布尔 limits.unlimited 时显示不限额选项，保留各项自定义限额。不提供时不提交新字段。整理详情继续调用 window.openCurator(id)，定时计划、仅本地和预算入口调用 window.agentConsole("", section)。

## 状态与核对

首页在当前可见记录为空时提供「新增记忆」和「接入客户端」，沿用原表单的「仅自己」默认值。任务服务取自 `worker.running`，本地自动巡检开关取自 `automation.enabled`。服务未运行时，已开启的巡检显示「待服务启动」。

首页随 overview 读取可选的 `release` 及 `health.flash`、`health.astra`。配置使用 configured，历史记录使用 last、status、model、diagnostic。model 只展示实际返回的版本。旧服务缺少 health 时仅用 providers 判断配置，调用状态留空提示。刷新不发探测请求。首页的 `usage[provider].missing` 覆盖近 7 天，用量页的 `usage.report` 按当前筛选汇总，缺失用量的行不估价。

本地查询标注未发云。咨询依据 keeper 写入 LocalAnswer.steps 的记录判断。明确的本地结束语表示未发云，模型步骤中 ok、invalid、mismatch、auth、rate 表明收到云端响应。超时或其他不确定结果保留送达未知提示。部分请求超时和保留本地结果可同时显示。没有可识别的步骤时仅显示已授权、是否发云未确认。该标记只说明本次咨询的路径，不代表每条检索来源都已发送。超时不自动重试。

检索返回 needs_review 时，答案和来源均提示待核对。引用片段与 Studio 当前可见、生效且同修订的正文或证据对照，确认是局部摘录时标出省略并可展开对应内容。版本不符时只展示接口返回的片段。

## 回归

在已安装 Playwright 和 Chrome 的环境运行 `node tests/desk_ui.cjs`。可设置 CHROME_PATH 和截图目录 AGENT_OUT。夹具拦截浏览器请求，仅用合成记录。覆盖两种布局、深浅主题、1440 与 390 像素视口、键盘、确认取消、过期与迟到响应。

联调可定位 `.desk-open`、`#desk nav [data-value]`、`#dkStatus`、`#dkPanel`、`#desk [data-d]`、`#desk [data-form]` 和 `#ac-limits [name=unlimited]`。
