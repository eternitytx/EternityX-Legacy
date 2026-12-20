# 提交项目草稿供本地 Agent 检查

当用户明确同意保存一条项目进度时，在 Codex、Hermes 原生插件或通用宿主中调用 `recall_propose_project`。stdio 与 Streamable HTTP 使用同一份 MCP 工具定义。已有客户端仍可使用原来的普通草稿、项目事件和[交接查询](bridge-handoff.md)。

## 提交一条草稿

```json
{
  "name": "recall_propose_project",
  "arguments": {
    "topic": "桦木",
    "branch": "feature/test",
    "title": "回归检查",
    "body": "独立环境验收完成",
    "stage": "tested",
    "evidence": "隔离检查第七次通过",
    "event_id": "lab-17",
    "consent": true
  }
}
```

Python 宿主用 `Recall(config).propose_project(**arguments)`。JSONL 宿主按[事件桥接器](bridge-events.md)的身份规则发送以下单行对象。绑定作者的配置还需要可信宿主传递匹配的 author_id。

```jsonl
{"event":"propose_project","role":"user","consent":true,"topic":"桦木","branch":"feature/test","title":"回归检查","body":"独立环境验收完成","stage":"tested","evidence":"隔离检查第七次通过","event_id":"lab-17"}
```

- 必填 topic、title、body、event_id 和布尔值 consent=true。上限依次为 80、100、800、256 字。只提交选定的单行摘要。不要提交原始对话、文件内容、个人路径或凭据。模式过滤无法识别所有敏感信息。
- branch 最长 120 字，省略时为空分支。保留大小写和完整分支名。stage 默认 unknown，按[项目档案](dossier.md)取值。除 unknown、proposed 外需提供 evidence，最多 300 字。即使填写 released，也只是待审核的自述。
- 宿主负责确认本人本次意图。工具参数中的同意标志本身不能证明身份。凭证必须有本人私有写权限，项目空间和作者由凭证决定。Hermes 还要求主代理和已通过当前会话作者检查的非机器人回合。显式工具不依赖自动采集开关。更新已复制的 Hermes 插件时需包含整个 adapters/recall 目录。
- 成功仅返回 id、revision、scope=private、status=draft。记录固定为 event 和 reported。不能提交 scope、status、certainty、owner、project、id 等额外字段。草稿不会进入生效档案或交接结果。成功回执仅证明已保存，不能证明已检查、已采纳或已上线。
- 用户已启用本地监听时，现有触发器会为新草稿安排检查。未启用时仍可手动选择草稿检查。工具不更改监听设置，不直接操作队列，不调用生成模型。

## 重试与错误

同一空间、本人和客户端内，每个事件使用稳定、唯一的编号。编号仅以带工具名的摘要提交。同编号、相同内容重试返回同一草稿，不重复触发检查。换客户端名称会改变幂等范围。更改内容或分支后复用旧编号会被拒绝。人工审核后重试不会重新开草稿。

MCP 失败时检查 isError，Hermes 和 JSONL 检查 error，Python 捕获 `adapters.recall.project.DraftError`。无效输入为 invalid_project_draft，权限不足为 unauthorized，旧服务未声明支持为 project_draft_unavailable。服务拒绝内容或编号冲突为 project_draft_rejected，原草稿已生效可能返回 draft_no_longer_pending。request_failed 表示结果未知，核实后只用原编号和原内容重试。不会自动重发、离线排队或降级写入。宿主身份不符时 Hermes 返回 unavailable，JSONL 返回 ignored。

## 隔离验证

```sh
python -B -m unittest discover -s tests -p test_project_draft.py -v
```

实装验证另设置 RECALL_TEST_PROJECT_HOSTS=1、RECALL_HERMES_SOURCE（已安装的 Hermes 源码根目录）和 RECALL_HERMES_PYTHON（该版本已装好依赖的 Python 解释器绝对路径）。测试在临时 HOME 中使用 Codex app-server 和 Hermes 原生 MemoryManager，使用临时回环服务和合成凭证，无需登录或发起模型会话。
