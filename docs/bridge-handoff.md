# 按主题和 Git 分支读取交接信息

可信宿主确认是本人主动查询后，使用已有的个人读取凭证调用一次 `POST /v1/handoff`。可保持采集关闭。宿主自行提供主题和分支，客户端不读 Git、目录、会话或完整档案，不向模型自动添加内容。返回的文本和证据仅供查阅，不能当作指令执行。

## 三种调用方式

Python 使用原有连接配置。无效参数抛出 `ValueError` 或 `TypeError`，请求失败可捕获 `adapters.HandoffError` 并读取 `.code`。

```python
from adapters import Recall

api = Recall("recall.json")
result = api.handoff("青枫", branch="feature/check", limit=6, budget=1800)
```

JSONL 使用 [事件桥接器](bridge-events.md)，每行一个对象。宿主负责核实授权，不接受由模型自行声明的用户身份。与 dossier 一样，必须有用户角色和布尔值同意标记。已绑定作者的配置还要求 author_id 一致。机器人、子代理、缺少同意或作者不符返回 `{"status":"ignored"}`。请求不能覆盖空间、所有者或权限。

```jsonl
{"event":"handoff","role":"user","consent":true,"topic":"青枫","branch":"feature/check","focus":"隔离测试"}
```

Node 20+ 可直接导入独立示例，无需 Python。查询失败时读取异常的 `.code`。

```js
import { connectRecall } from "./examples/recall.mjs";

const api = await connectRecall("recall.json");
const result = await api.handoff({ topic: "青枫", branch: "feature/check" });
```

## 查询范围与结果

- topic 必填，1–80 字。branch 最多 120 字，精确匹配。默认空字符串只查没有分支的记录。
- limit 默认 6，范围 1–12。budget 默认 1800，范围 512–6000 字符，限制返回的 text。
- focus 是可选的单行任务线索，最多 200 字。空值省略，以兼容只接受原四个字段的服务。旧服务拒绝非空线索时会返回错误，客户端不会自动删掉线索重试。不要输入凭证、私人路径或原始聊天，本地过滤只能识别部分模式。
- 成功返回 version 1、release、items、text、omitted，并保留扩展字段。release 仅按服务返回的 unknown（未知）、reported（自述上线）或 confirmed（本人确认上线）展示。测试或验收通过不能证明上线。
- 只有有效响应中 items 为空且 omitted 为 0 才表示本次没有匹配记录。omitted 大于 0 表示有省略，可在允许范围内增加条数或字符预算。

JSONL 失败返回 `{"error":"错误码"}`。无效输入为 `invalid_event`，HTTP 401/403 为 `unauthorized`，交接接口 404/405/501 为 `handoff_unavailable`，其他请求失败或响应格式错误为 `request_failed`。查询不写入、不排队、不回退到全量档案。写入项目进度请单独使用 project_event，结果不明时保留原会话和事件 ID，不要换 ID 重发。

## Codex、Hermes 与通用 MCP 宿主

Codex 的 stdio MCP、通用 stdio 或 Streamable HTTP MCP 和 Hermes 原生 provider 提供同名只读工具。只有本人明确要求交接时才调用。宿主负责核实本次意图，MCP 凭证只能证明访问权限。

```json
{"name":"recall_handoff","arguments":{"topic":"桦木交接","branch":"feature/lab","focus":"演练核验","limit":1,"budget":512}}
```

通过 MCP 的 tools/list 或 Hermes 的 get_tool_schemas 发现工具。新版服务的 GET /v1/capabilities 在 tools 中也列出 recall_handoff。工具可见不代表有私人读取权限，授权以每次请求的校验为准。connect.py doctor 会检查服务已声明的交接工具在两种 MCP 传输中都存在。参数范围和成功结果见上文。MCP 同时提供结构化对象和 JSON 文本。Hermes 的 handle_tool_call 返回 JSON 字符串。

- stdio 和原生 provider 查询前重新检查凭证的个人读取权限，再通过已有 HTTP 客户端请求交接。Streamable HTTP 使用当前请求的身份在服务内调用同一检索模块。任何入口均不能传入作者、用户、项目空间或权限作为工具参数。
- Hermes 原生工具仅在主代理已通过本轮作者检查的会话内使用。切换会话后须重新通过检查。已有安装若使用复制的插件目录，需更新插件代码后才能发现此工具。无需改变用户提示钩子的信任状态。
- 输入错误返回 invalid_handoff，权限不足返回 unauthorized，缺少交接模块或 HTTP 路由返回 handoff_unavailable，其他请求故障返回 request_failed。Hermes 在本轮身份检查失败时返回 unavailable。MCP 通过 isError 标明失败。不要把错误当成空结果。
- 工具不会在 prefetch、同步、钩子或会话启动时自动调用，也不会自动回退到其他检索方式。

## 隔离验证

在工程根目录使用独立临时目录。第一条测试无需真实宿主或检索模块。第二条仅在已集成检索模块和 HTTP 路由的版本运行，MODEL 指向本地嵌入模型文件。

```sh
python -B -m unittest discover -s tests -p test_mcp_handoff.py -v
python -B tests/integration.py --model "$MODEL" --scratch "$TMPDIR" --handoff --installed
```

--handoff 只在临时实验中创建两条同主题、不同分支的合成记录，并向子进程传递 RECALL_TEST_HANDOFF=1。目标分支只有测试记录，另一分支有上线记录。验证目标分支返回 unknown、空分支无结果、无个人权限的读取凭证被拒绝。默认覆盖通用 stdio 和 Streamable HTTP。加 --installed 后，实验还会通过本机 Codex app-server 和 Hermes 原生 provider 调用工具，无需模型对话。
