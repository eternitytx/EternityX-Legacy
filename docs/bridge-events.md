# 使用 JSONL 或 Python 交接项目进度

需要支持 [项目档案 v1](dossier.md) 的服务端。给每个可信宿主发放独立的含个人权限的凭证，写入需个人读写权限。使用 `connect.py bridge` 生成独立目录，按生成的 `bridge.json` 启动命令，每行输入一个 JSON 对象。下方示例适用于未绑定作者的本地单人配置。外部私聊使用 `--author-id` 绑定，并在每个事件中传入相同的字符串 `author_id`。群聊事件会被跳过。详见[生命周期事件](connectors.md#生命周期事件)。

## 明确记录一条项目进度

用 `--capture explicit` 或 `--capture drafts` 允许处理明确请求，默认 `off` 不写。以下两条事件均须由可信宿主核对用户身份和本次意图，传入 `role=user`、`consent=true`。不得直接把模型生成的 JSON 或不受信任的聊天内容当成用户授权。桥接器跳过标明机器人或子代理的事件，无法验证宿主是否如实标记。

```jsonl
{"event":"project_event","role":"user","consent":true,"topic":"青枫","title":"排班冲突检查","body":"已通过隔离测试，尚未发布。","session_id":"session-A","event_id":"turn-42","stage":"tested","branch":"feature/check","evidence":"集成测试 run-42 通过"}
{"event":"dossier","role":"user","consent":true}
```

- `project_event` 仅发送有意选择的单行摘要，标题最多 100 字，正文最多 800 字，项目名最多 80 字。阶段和证据沿用项目档案契约。不得传完整聊天、原始文件、私密路径或凭据。规则只能过滤部分已知模式。
- 写入为本人私有、事件类、自述。两种启用模式均按显式请求处理，服务端仍可能将冲突转为草稿。请检查返回的 `status`。未获授权返回 `ignored`，输入错误返回 `invalid_event`，接口或网络错误返回 `request_failed`。写入回执仅含 ID、状态、范围和修订号。
- 宿主应生成稳定的会话 ID 与会话内唯一的事件 ID，各为 1–256 个字符。桥接器传递会话指纹和组合事件指纹。超时可用原值原文重试，更新内容另发事件。项目事件不进入离线明文队列。
- `dossier` 是独立读取请求，不受写入采集开关影响。仅供有权查看当前个人档案的界面或宿主使用。不允许指定其他人或空间，不要把返回的整份档案自动发给外部模型。

## Python 客户端

```python
from adapters import Recall

client = Recall("recall.json")
# 可信宿主完成身份与本次授权核对后，才调用写入。
result = client.submit_project_event(
    topic="青枫", title="排班冲突检查", body="已通过隔离测试，尚未发布。",
    session_id="session-A", event_id="turn-42", consent=True,
    stage="tested", evidence="集成测试 run-42 通过", branch="feature/check",
)
if result is not None and result["status"] == "active":
    records = client.dossier()["items"]
```

Python 调用方直接负责来源与身份校验。未启用写入或未明确同意时返回 `None`。无效输入和传输失败会抛出异常，调用方不得把异常当作写入成功。
