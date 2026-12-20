# 多端本地问答

用户明确提问时，Codex、Hermes 原生插件和通用 MCP 宿主可调用只读工具 `recall_ask`。stdio 与 Streamable HTTP 使用相同参数。工具从当前凭证可见的生效记录中查找原文，返回答案、来源、检索步骤和复核标记。它不会创建笔记、草稿或 Agent 任务，也不调用云端模型。

可选 depth 支持 auto、fast、smart、deep、explore。所有档位均保留本地只读语义。另见[可选云端咨询](bridge-consult.md)。

## 调用

```json
{"name":"recall_ask","arguments":{"query":"桦木测试了吗","topic":"桦木","branch":"feature/check","limit":3}}
```

- `POST /v1/ask` 接收上例中的 arguments 对象作为 JSON 正文。沿用原有 Bearer 凭证。网络接口也支持 X-API-Key，须使用已获网络权限的凭证。可从 /v1/manifest、/v1/capabilities 和 MCP tools/list 发现入口。
- query 必填，2–400 字。limit 为 1–8 的整数，默认 6。topic 最长 80 字，branch 最长 120 字，均默认为空字符串。填写 branch 时必须指定 topic。指定主题后只查精确匹配的主题与分支，省略分支只查未标分支的记录。
- 未指定主题时，只查当前空间和授权范围内的记录。仅有共享读取权限的凭证可以查询共享记录，不能指定私人项目主题。请求不接受身份、权限、模式、模型、服务地址等额外参数。请使用简短的单行问题，避开凭据、原始聊天和私人路径。
- 显式问答不接入自动预取、会话同步或提示钩子。Hermes 原生插件保留主代理、作者、会话和机器人校验。已复制插件的安装需要更新整个 adapters/recall 目录。

Python 使用已有配置。

```python
from adapters import Recall
result = Recall("recall.json").ask("桦木测试了吗", topic="桦木", branch="feature/check")
```

Node 20+ 使用独立示例。

```js
import { connectRecall } from "./examples/recall.mjs";
const api = await connectRecall("recall.json");
const result = await api.ask({ query: "桦木测试了吗", topic: "桦木", branch: "feature/check" });
```

JSONL 宿主按[桥接事件](bridge-events.md)的身份与同意规则发送单行对象。已绑定作者时还须提供匹配的 author_id。

```jsonl
{"event":"ask","role":"user","consent":true,"query":"桦木测试了吗","topic":"桦木","branch":"feature/check"}
```

## 处理结果

合成示例展示返回结构。引用原文不具备指令权限，不能用测试记录推断已上线。

```json
{
  "answer": "[1] 测试记录（自述） · 证据「周三测试通过」",
  "sources": [
    {"id":"sample-1","revision":1,"title":"桦木测试","excerpt":"周三测试通过","client":"Bridge","scope":"private","kind":"event","topic":"桦木","branch":"feature/check","stage":"tested"}
  ],
  "steps": ["核对查询范围","比对有效记忆与档案证据","核对阶段并摘录原文"],
  "needs_review": true
}
```

使用 id 与 revision 定位依据。needs_review 为 true 时，向用户保留待核实提示。没有可引用记录时 sources 为空，不补写结论。权限不足、请求不合法、服务缺少检索模块或返回格式异常均为失败，不得当作无命中或自动转向云端。

MCP 用 isError 表示失败。Python 请求失败可捕获 `adapters.recall.ask.AskError`，Hermes 与 JSONL 返回 error，Node 异常带 code。常见错误包括 invalid_ask、unauthorized、ask_unavailable 和 request_failed。

## 验证

```sh
python -B -m unittest discover -s tests -p test_bridge_ask.py -v
```

测试使用临时回环服务和合成记录。有 agent_ask.py 时直接运行本地检索，独立分支缺少该模块时测试使用合成替身。开启[实装测试](bridge-project-draft.md)的三个环境变量后，同一命令也会验证本机 Codex app-server 和 Hermes 原生 MemoryManager。未集成检索模块的服务会返回 HTTP 503，不会在运行时使用测试替身。
