# 本地检索深度与可选云端咨询

普通提问继续用 [recall_ask](bridge-ask.md) 或 `POST /v1/ask`。选择更深的检索档位不会打开云端咨询。未指定 depth 时，客户端沿用旧请求，不额外发字段。

| depth | 选择 |
|---|---|
| auto | 服务端自动选择，默认值 |
| fast | 极速 |
| smart | 智能 |
| deep | 深度 |
| explore | 探索 |

例子按主题和精确分支在本地检索。

```json
{"name":"recall_ask","arguments":{"query":"桦木测试了吗","topic":"桦木","branch":"feature/check","depth":"deep"}}
```

本版桥接层遇到尚未支持 depth 的本地检索模块，会沿用原有本地策略。旧版 HTTP 服务器可能拒绝带有 depth 的请求。缺少证据时请保留 needs_review 和原文引用，不要推断完成、验收或上线。

## 启用咨询

云端咨询可能产生费用，也可能将问题和获准的材料摘录发送给外部服务。只有用户明确同意本次咨询时才调用。宿主必须先核实意图，不能让模型自行决定用户已授权。只允许本人私有读或写凭证，最终还需要服务端为该客户端绑定许可。宿主配置和 consent 均不能授予服务端权限。

- stdio MCP、Codex、Hermes 原生、JSONL、Python 与 Node 使用连接配置 `"allow_consult": true`。默认关闭。生成新连接时用 `connect.py` 的 `--allow-consult`，省略时继承源配置，`--no-allow-consult` 可明确关闭。已复制的 Hermes 插件需要更新整个 adapters/recall 目录。
- Streamable HTTP MCP 在初始化、工具发现和调用的请求头中显式设置 `X-Recall-Consult: 1`。不带该头的会话保留基础工具集。默认读凭证 5 项、写凭证 7 项。启用后，具有私人权限的客户端多一项 recall_consult。使用 tools/list 查看当前工具。可见不等于服务端已批准调用。
- 工具调用和客户端方法都要求本次布尔值 `consent=true`。JSONL 还要求用户角色，原生 Hermes 保留主代理、当前会话、作者和机器人检查。没有自动调用、失败重试、云端降级或模型切换。超时后先核对服务端记录，避免重复计费。
- 直接 REST 调用方在获得本次同意后，显式向 `POST /v1/consult` 发送请求。沿用现有 Bearer 认证或网络监听器的 API Key。请求正文只包含下列 arguments 中的 query、topic、branch、limit、depth，**不发送 consent**。云端许可、材料筛选和模型选择由服务端控制。不得传递消息历史、原文数组、其他身份、模型、地址或凭据。

```json
{"name":"recall_consult","arguments":{"query":"桦木测试了吗","topic":"桦木","branch":"feature/check","limit":3,"depth":"smart","consent":true}}
```

```jsonl
{"event":"consult","role":"user","consent":true,"query":"桦木测试了吗","topic":"桦木","branch":"feature/check","depth":"smart"}
```

Python 使用 `api.consult("桦木测试了吗", topic="桦木", branch="feature/check", depth="smart", consent=True)`，Node 使用 `await api.consult({query:"桦木测试了吗", topic:"桦木", branch:"feature/check", depth:"smart", consent:true})`。问题 2–400 字，limit 1–8，默认 6。指定分支必须同时指定主题。只发简短问题，不含私密、本地限定、凭据或个人信息。客户端模式过滤只能识别部分已知形式。

返回值与本地问答一致，包含 answer、sources、steps 和 needs_review。consult_disabled 表示未启用，invalid_consult 表示输入或本次同意不合要求，unauthorized 表示凭证或服务端许可不足。consult_unavailable 和 request_failed 都不能当作无结果。

## 集成与测试

服务在静态目录挂载之前注册 `POST /v1/consult`，使用 `adapters.ask_api.ConsultQuestion` 和 `LocalAnswer`。REST 和 HTTP MCP 共用该处理器，HTTP MCP 在进程内转交已认证请求。服务端必须按当前身份检查私人权限、客户端绑定、可外发来源和版本。仅凭 allow_consult、请求头或工具参数不能判断绑定状态。没有后端时请求失败，不会另选模型。

```sh
python -B -m unittest discover -s tests -p test_bridge_consult.py -v
python -B tests/integration.py --model .lab/models/bge-small-zh-v1.5-f16.gguf --scratch "$TMPDIR" --handoff --node
```

第一条使用合成咨询处理器，可按[实装测试说明](bridge-project-draft.md)启用本机 Codex 和 Hermes。它验证工具、请求、权限拒绝与响应传递，不代表云端服务调用成功。第二条验证旧客户端和本地检索、交接兼容性。

## 授权与超时验收

HTTP MCP 将已验证的原始连接地址和网络身份传给进程内咨询接口。调用前和交付答案前都重新验证凭证及网络权限。SDK 对网络凭证在咨询成功后再读取一次 capabilities，复核客户端、空间、本人和权限。授权检查失败时不交付答案。撤销权限不能追回模型已收到的材料。

服务端等待队列的上限为 80 秒。Python 咨询请求使用 90 秒套接字超时，Node 和 HTTP MCP 咨询设置 90 秒时限。新生成且显式启用咨询的 Codex 配置使用 100 秒工具时限。旧配置保持原样。consult_timeout 表示等待超时，consult_stale 表示来源或授权已变化，rate_limited 表示请求被限流。不要自动重试或转发错误正文。

在临时 HOME 中运行以下测试。按实装测试说明设置环境变量后，同一组测试会在本机 Codex app-server 和 Hermes 原生插件中调用网络授权的临时服务。测试使用双回环端口、真实路由和队列、合成记录及模拟模型回复。

```sh
python -B -m unittest discover -s tests -p test_consult_network.py -v
```

其中 test_rest_network_revocation_in_flight 在模型调用已开始时撤销网络授权，要求直接 REST 响应为 401 或 403，且不含答案或引用。该断言需与服务端撤权逻辑一起验收。
