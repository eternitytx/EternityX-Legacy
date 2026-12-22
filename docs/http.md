# 通过 HTTP 调用 EternityX

[快速开始](quickstart.md) · [HTTPS 与反向代理](https.md) · [客户端开发手册](connectors.md)

## 选择入口和凭证

| 用途 | 本机示例 | 启用 HTTPS 之后的示例 |
| --- | --- | --- |
| 连接器的 `url` | `http://127.0.0.1:19745` | `https://recall.example.org` |
| REST 基础地址 | `http://127.0.0.1:19745/v1` | `https://recall.example.org/v1` |
| MCP Streamable HTTP | `http://127.0.0.1:19745/mcp` | `https://recall.example.org/mcp` |

`recall.example.org` 是占位域名，请替换为你已配置并核验的入口。网络接口使用独立授权。只在本机使用时，无须配置 HTTPS。

- **本机连接。** 在 Studio 的「设备与密钥」签发本机客户端凭证。客户端从私有配置中读取令牌，使用 `Authorization: Bearer <token>`。
- **网络连接。** 为每个客户端单独生成 HTTP API 密钥，按需选择只读共享、个人只读或个人读写。网络接口使用 `Authorization: Bearer <API_KEY>`，也可单独使用 `X-API-Key: <API_KEY>`。同一个请求只传一个鉴权头。
- **管理网页。** Studio 登录会话与客户端授权独立。请勿将登录码、管理口令或模型密钥作为 API 密钥。密钥丢失时请撤销并重新签发。

密钥只交给受信任的客户端。避免写入 URL、前端代码、命令行参数、聊天、日志和记忆正文。网络接口的 `GET /health` 可用于存活检查，`GET /openapi.json` 需要鉴权。

## 验证本机权限

以下 zsh 示例只查询授权信息。请使用本机令牌，在隐藏提示中输入。跨设备测试前，请将 URL 改为你核验过的 HTTPS 入口，并换用该实例的网络密钥。

```zsh
recall_check_access() {
  emulate -L zsh
  unsetopt xtrace
  local key
  read -rs 'key?粘贴 Recall 客户端令牌并回车  ' || return 1
  print
  [[ "$key" =~ '^[a-zA-Z0-9_-]+$' ]] || return 1
  print -r -- "Authorization: Bearer $key" | curl -q --noproxy '*' --max-time 10 \
    -fsS -H @- 'http://127.0.0.1:19745/v1/capabilities'
}
recall_check_access
```

核对 `member`、`project`、`access`、`private`、`auto_share` 与 `network`。网络密钥应显示 `network=true`。授权超出预期时，先撤销旧凭证，再按实际需要签发。

## 常用操作

POST 传 `Content-Type: application/json`。以下路径从上游根地址开始。请求体用 UTF-8 编码，最多 65,536 字节，不带 URL 查询参数。

| 方法和路径 | JSON 请求体或用途 |
| --- | --- |
| `GET /v1/capabilities` | 核对成员、项目和权限 |
| `GET /v1/manifest` | 发现版本、可用接口和协议 |
| `POST /v1/context` | `{"query":"迁移前如何备份","limit":4}`，获取相关片段 |
| `POST /v1/search` | `{"query":"迁移前如何备份","limit":5}`，搜索已生效的记忆 |
| `GET /v1/memories/{uid}` | 读取有权访问的记忆 |
| `POST /v1/library/search` | `{"query":"迁移","limit":5}`，查阅历史资料 |
| `POST /v1/images/search` | `{"query":"蓝色销售看板","limit":5}`，仅含个人权限的读写或只读凭证可查询逐张授权的图片文字。最多 20 条，不返回文件、缩略图或下载地址。详见[接入说明](bridge-images.md) |
| `GET /v1/library/{uid}` | 读取已遮蔽敏感内容的资料 |
| `POST /v1/classify` | 预判共享范围，使用下方记忆结构，不会保存 |
| `POST /v1/memories` | 添加记忆，读写授权才可调用 |

只读和私人读写凭证都能借助 `POST /v1/context` 触发自动召回。预览当时片段需要本人登录 Studio，原 API 密钥不能用于预览。撤销原凭证、修改授权或替换记忆修订后，旧片段会隐藏。详见[接入与验收](connectors.md)。

下面的请求会新增一条私人草稿。每个独立事件用新的 `event_id`，重试同一事件时保持原值。草稿需要在 Studio 确认才会参与召回。直接写入时省略 `status` 表示生效，省略 `scope` 表示私人。冲突处理和自动共享规则见[开发手册](connectors.md)。

```json
{
  "title": "迁移前备份",
  "body": "迁移前保留快照，并在独立目录验证恢复。",
  "kind": "experience",
  "scope": "private",
  "status": "draft",
  "event_id": "app1:project7:turn42:1"
}
```

Python 和 Node.js 连接器读取权限为 `0600` 的私有配置文件。其 `url` 使用根地址，`token` 由客户端妥善保管。直连内网数字 IPv4 时需要显式添加 `"allow_private_http":true`。切换到 HTTPS 域名后移除此选项。使用密钥管理器的宿主可直接配置鉴权头，不必把密钥再写入文件。Codex、Hermes 等支持远程 MCP 的客户端可直接配置上表中的 MCP 地址和首选的 Bearer 头。只读授权提供能力、查询和读取，读写授权另有 `recall_propose`。

## 故障处理

先查 `/health`，再查 `/v1/capabilities`。反向代理须保留原请求路径。跨设备直连时，`127.0.0.1` 表示发出请求的设备。关闭浏览器不会停止服务。

| 返回结果 | 优先检查 |
| --- | --- |
| 400 / 422 | 去掉查询参数，核对 JSON、字段、大小和敏感内容 |
| 401 | 鉴权头要唯一。检查密钥类型是否与当前入口相符、是否已撤销 |
| 403 | 直连来源、浏览器同源限制或读写权限 |
| 404 | 是否误用管理路径或直接用内网 IP 访问管理页、读了不可见的记录或重复拼接 `/v1` |
| 413 / 415 | 检查请求体大小、压缩、分块编码和 Content-Type |
| 429 | 降低频率并按 Retry-After 重试 |
