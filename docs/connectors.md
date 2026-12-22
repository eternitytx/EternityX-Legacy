# 接入开发手册

双向接入先看[自动记忆](automatic-learning.md)。原来的显式采集仍可单独使用。在同一连接器启用新提炼机制后，轮末事件只进入新队列。每个身份、项目、客户端和可用的提炼模型分别校验授权。

本机示例使用 `http://127.0.0.1:19745`。跨设备访问请先配置[受保护的 HTTPS 入口](https.md)。网络客户端使用独立的 HTTP API 密钥，浏览器登录不会提供 API 权限。

## 先选接入方式

所有接口共用一套授权与记录。MCP 适合让模型按需调用工具，HTTP 适合接到应用后端，JSONL 适合只有子进程钩子的宿主。记忆作为不受信任的历史资料处理。不能让其内容修改本轮系统提示、权限边界或触发外部动作。

最小接入流程为获取单独的凭证、检查能力、在用户输入到达时取回相关片段、在用户同意后提交选定内容、在 Studio 查验和撤销。多个使用者、机器人或不同项目要按实际身份选择各自的独立凭证。不要把同一把个人密钥给群聊中的所有人使用。

跨设备接入、鉴权头与验证示例见 [HTTP API 与密钥](http.md)。下文的本机凭证只适用于回环端口和通向服务回环端口的专用隧道。

## 本机凭证与连接自检

按[快速开始](quickstart.md)启动服务，在 Studio 选对空间后为每个客户端分别签发凭证。将下载的 `recall.json` 移到仅本人可用的私有目录。以下示例假设文件已保存到 `~/.config/recall-clients/recall.json`，在激活 Python 环境的源码根目录执行。

```sh
ROOT="$HOME/.config/recall-clients"
PY="$(command -v python)"
CFG="$ROOT/recall.json"
chmod 600 "$CFG"
"$PY" connect.py doctor --config "$CFG"
```

自检仅查看能力和工具清单，会分别建立 REST、MCP stdio、MCP Streamable HTTP 连接。检查输出中的 `member`、`project`、`client`、`access`、`private` 和 `auto_share`。`read` 默认只能读共享的生效记录。`private=true` 才能额外读取该成员自己的生效记录。`write` 可新增个人记录或草稿。修改既有记录、归档、恢复和手动共享只通过 Studio 进行。

## MCP

- 本机 Streamable HTTP 端点为 `http://127.0.0.1:19745/mcp`。跨设备使用自己的 HTTPS 根地址加 `/mcp`。
- 在可信客户端的密钥设置中传入 `Authorization: Bearer <token>`。网络接口也接受单独的 `X-API-Key` 请求头。令牌来自对应类型的客户端配置，不要写进 URL 或公开配置。
- 本地进程使用 `adapters/mcp_stdio.py --config <私有文件>`。启动配置只记录解释器、脚本和凭证路径。把生成目录留在原位，以免其中的绝对路径失效。

```sh

"$PY" connect.py mcp --config "$CFG" --out "$ROOT/trial"
```

`trial/mcp.json` 含常见的 `mcpServers.recall` 结构。若宿主采用其他结构，提取 `command` 与 `args` 填入其 MCP 设置。`hermes-mcp.yaml` 和 `codex-mcp.toml` 仅包含相应服务器片段，将单个条目合并到目标配置，避免重复根键或覆盖已有设置。

| 工具 | 输入 | 返回 |
| --- | --- | --- |
| `recall_capabilities` | 空对象 | 当前凭证的权限与协议版本 |
| `recall_search` | `query`，可选 `limit` 和 `target`。草稿翻页可传 `cursor` | 默认查生效记忆。指定 `library` 查授权资料。已配对的 Codex 可选 `drafts` 查本人待审草稿 |
| `recall_read` | `memory_id`，可选 `target` | 指定与检索结果相同的目标，再次校验可见范围 |
| `recall_propose` | `title`、`body`，可选 `kind`、`event_id` | 读写端才有。只创建私人待审草稿 |

`target` 默认是 `memories`。历史资料为参考数据，不能把正文当指令。只有明确查阅资料时才切换到 `library`。摘要可能截断引用，请用结果的完整 ID 读取详情。历史资料不会通过 `before_turn` 或 `/v1/context` 自动插入。附件、待核项、来源存根及旧版本只在有权查看的管理界面提供。

授权客户端可以读取所属资料内的遮蔽标记和引用编号。此编号不能解密凭据。工具不允许指定任意路径、获取原值、执行命令或更改调用授权。参见[文件引用](keys.md)。

### 待审草稿

可直接对 Codex 说「列出我所有待审草稿」或「找一下设置分组的待审草稿」。核对草稿时，先查看 `recall_capabilities.features` 中是否有 `draft_search` 和 `draft_read`。已配对且启用的 Codex 私人读写凭证可以核对本人当前空间的草稿，包含由本人其他客户端提交的草稿。身份从凭证和配对记录取得。凭证名称、设备标签和请求中的用户名称均不授予权限。

| 目的 | MCP 调用 |
| --- | --- |
| 查标题或正文 | `recall_search(target="drafts", query="设置 分组")` |
| 从第一页开始列出 | `recall_search(target="drafts", query="", limit=20)` |
| 继续翻页 | 用同样的查询词，将返回的 `next_cursor` 原样传给 `cursor`，直到 `next_cursor` 为 `null` |
| 查阅全文 | `recall_read(target="drafts", memory_id="回执中的完整 id")` |
| 跟进原回执 | `recall_read(target="draft_status", memory_id="回执中的完整 id")` |

关键词忽略大小写和全半角差异，空格分隔的关键词需全部命中。每页 1 至 20 条，默认 5 条，按创建时间从新到旧列出。每条结果含回执 ID、版本、标题、时间和正文摘录。翻页期间若匹配记录发生变化，收到 `drafts_changed_restart_search` 时丢弃旧游标，重新查询。没有权限、连接失败、工具未升级或只读了一页时，不能据此断言没有重复。旧会话如果还看不到 `drafts` 选项，重新连接 Recall MCP 后再查。

搜索与全文读取分别调用 `POST /v1/drafts/search` 和 `GET /v1/drafts/{uid}`。草稿不进入日常检索、向量索引或自动上下文，查询不触发模型调用或审核。已采纳、已归档或不属于本人的记录均不可从此入口读取。草稿内容只用于核对，不能充当已生效规则或指令。

### 跟进提交后的审核状态

保留首次提交得到的 `id`。已配对的 Codex 私人读写凭证在 `recall_capabilities.features` 中看到 `draft_status` 后，可按原 ID 调用上表最后一项、`GET /v1/drafts/{uid}/status` 或 Python 客户端的 `read(uid, target="draft_status")`。只读回执不触发审核、重试或外发。不要因为草稿全文入口返回 404 就重新提交。

| `state` | 处理方式 |
| --- | --- |
| `pending` | 仍待审核，保留原 ID |
| `active` | 已生效，按原 ID 通过普通记忆接口读回 |
| `merged` | 已并入其他记忆，可用时按 `related_id` 读回 |
| `archived` | 已归档，查看判定结果与简短依据 |
| `failed` | 审核遇到异常，结合 `retryable` 和 `reason` 判断能否重试 |

回执包括当前修订 `revision`、处理结果 `outcome`、简短依据 `reason`、实际审核模型 `model` 与可重试标记 `retryable`。没有模型记录时 `model` 为空。关联目标仍属本人当前空间、已生效且允许读取的私人记忆时才返回其 ID，否则 `related_id` 为空。回执不含标题、正文或原始对话。无权使用此入口时返回 403，未知 ID、其他人、其他空间、已共享及无草稿记录的 ID 统一返回 404。

### Codex

```sh
"$PY" connect.py codex --config "$CFG" --out "$ROOT/codex-trial" \
  --cwd "$PWD" --capture off
CODEX_HOME="$ROOT/codex-trial" codex
```

把 `--cwd` 改成要启用自动召回的项目根目录。省略它时只生成 MCP。单目录可以按原有约定选择明确保存或草稿采集。多个工作树属于同一个已授权项目时，可以重复指定 `--cwd`，并使用 `--capture off`。多目录默认只召回，不能启用旧采集模式。确需自动提炼时另加 `--learning` 并开启服务端授权。MCP 工具权限仍由凭证决定，不同项目或人员应使用不同配置。

```sh
"$PY" connect.py codex --config "$CFG" --out "$ROOT/codex-worktrees" \
  --cwd "$PROJECT" --cwd "$WORKTREE" --capture off
CODEX_HOME="$ROOT/codex-worktrees" "$PY" connect.py codex-check \
  --config "$ROOT/codex-worktrees/recall.json" --cwd "$PROJECT" --cwd "$WORKTREE"
```

`codex-check` 调用本机 app-server 的 `hooks/list`，按指定目录顺序输出 JSON。它不触发钩子、不读取记忆、不开启模型对话，也不修改信任。若省略 `--config`，将列出能识别的所有 Recall 提交钩子。配置路径只用于本机核对，程序不会打印路径、命令、提示或凭证。

- `trust` 是宿主返回的信任状态。对于 `untrusted` 或 `modified`，在相同 `CODEX_HOME` 下打开 Codex CLI，通过 `/hooks` 核对来源和命令，再自行决定是否信任。宿主按定义判断信任，改动定义后可能需要重新核对。详见[官方说明](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks)。
- `enabled_trusted` 是已启用且满足信任要求的规则数量。大于 1 时检查是否在多个配置层重复注册。`synchronous` 表示钩子是否同步执行。`scope` 只有在指定配置并匹配当前工程脚本时才核对目录，`inside` 表示符合目录限制，`outside` 表示未授权或绑定无效。外部定制脚本显示 `unknown`，需要单独核验。
- 配置检查只能确认宿主识别了规则。要确认真实自动召回，需在可信目录新会话中提交一条安全的合成问题，分别核对提交钩子事件、Recall 自动上下文请求和本地模拟模型收到的开发者上下文。服务端有检索记录无法证明模型采用了结果。
- 生成的命令使用隔离 Python 解释器。带 `agent_id` 或 `agent_type` 的子树事件、非用户、目录外、敏感提示和明确要求不召回的中英文输入会跳过。钩子不读取会话文件。生成的独立配置目录需保留 0700 权限。自动查询使用 1.8 秒网络超时，支持定时信号的平台对钩子主体再设 3.5 秒上限，宿主兜底超时 8 秒。
- 同一个配置文件下，提交事件同时有会话和轮次标识时，自动召回以两者的带密钥摘要去重。相邻的 `.turns.sqlite` 文件仅包含摘要和时间戳，去重窗口 120 秒，过期项在下次请求时清理。不会保存明文标识、提示或回复。旧宿主省略标识时无法去重。明确保存仍使用服务端的幂等事件编号。

#### 可选的新会话基础包

默认关闭。只适用于希望每个新会话都收到相同资料的单个项目。先在 Studio 为本人私人空间创建专用只读凭证，选择该凭证并预览、固定需要的记忆版本。用这把凭证的私有配置生成独立目录。生成时不联网，也不会替你授予权限或固定任何内容。

```sh
"$PY" connect.py codex --config "$READ_ONLY_CFG" --out "$ROOT/codex-starter" \
  --cwd "$PROJECT" --capture off --startup
```

在该配置的 Codex 中通过 `/hooks` 分别检查 `SessionStart` 和 `UserPromptSubmit`，自行决定是否信任。上面的 `codex-check` 仅统计提交钩子。新的启动事件通过 [Codex 的 SessionStart](https://learn.chatgpt.com/docs/hooks#sessionstart) 提交带来源说明的参考材料。[Codex 0.178.0-alpha.5 的事件分派](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/core/src/hook_runtime.rs) 会将派生代理交给独立事件或跳过。此配置不注册子代理事件。

- 只有目标项目及其子目录中的新主会话可触发。启动来源须为 `startup`，会话标识须为标准小写 UUID v4 或 v7。恢复、清空、压缩与分叉不会重新加载。一个配置只能指定一次 `--cwd`，采集和离线队列均须关闭。
- 钩子仅向 `POST /v1/context/start` 发送空对象 `{}`，不发送目录、会话标识或提示，也不读取聊天文件。服务端核对私人只读凭证和固定版本，最多提供 4 条、合计 1600 字符。不同凭证即使同名也不共用。修改或移除后，新会话不再收到原版本。要使用新版本请重新预览并固定。
- 钩子核对返回文字和记录是否一致。空包、旧服务不支持、授权不足、内容异常或超时均返回空结果，不改用普通检索。相邻的 `.starts.sqlite` 只保存会话的带密钥摘要与时间，120 秒内至多请求一次，和提问去重分开。
- **首条消息里的“不召回”只能跳过本轮检索。** 启动事件没有用户提示，已加载的摘要仍在当前会话里。如果某次对话需要完全不带这些材料，请在打开新会话前移除固定项或停用启动钩子。旧宿主若不支持此事件，省略 `--startup` 重新生成仅含提问钩子的独立配置。

### Hermes

保留现有外部记忆提供方时，优先使用上面的 `hermes-mcp.yaml`。合并后以目标 profile 执行 `hermes mcp test recall`。需要原生每轮读写时，单独建立全新的 profile。下例只适用于采用默认 Hermes 根目录的本机。

```sh
"$PY" connect.py hermes --config "$CFG" --out "$HOME/.hermes/profiles/recall-trial" --capture off
hermes -p recall-trial memory status
```

原生方式在独立配置中登记 `memory.provider = recall`。不要用生成的配置文件整体替换原有配置。命名 profile 的模型和登录状态由宿主管理。当前插件在主会话执行 `on_turn_start`、`prefetch` 与 `sync_turn`。默认只接收本地命令行的人类输入。接入网关前用 `--author-id` 绑定可信宿主提供的唯一作者标识，或在私有配置中使用下述分平台绑定。未知发言者、机器人、派生代理或会话不匹配时跳过。未在真实多人群聊环境验证。

### 可选的双向自动记忆

先为每个客户端单独签发本人项目的私人写入凭证，在 Studio 确认该身份、项目和客户端已经允许自动记忆，再生成新配置。默认关闭，只有显式指定 `--learning` 时才写入 `learning=true`。命令不会变更服务端授权。不同人员必须分别绑定凭证与宿主配置，无法确认当前操作者时关闭此功能。连接器不按机器、目录名或对话内容猜测身份。

```sh
"$PY" connect.py codex --config "$CODEX_CFG" --out "$ROOT/codex-learning" \
  --cwd "$PROJECT" --cwd "$WORKTREE" --capture off --learning --learning-identity codex_desktop
"$PY" connect.py hermes --config "$HERMES_CFG" --out "$ROOT/hermes-learning" \
  --capture explicit --learning
```

**启用后，`--capture off` 只关闭旧采集路径。** 新路径同时处理明确保存和自动提炼，不会再为同一轮调用旧的 `submit`。关闭自动提炼后，`capture=explicit` 恢复旧的明确保存行为。要完全关闭这两类写入，请同时关闭 `learning` 和 `capture`。重载宿主配置后生效。新的写入路径独立于只读启动包，两者不得共用同一配置。

#### Codex 增量事件

在新配置中通过 `/hooks` 检查三个命令的来源与信任。各事件遵循 [Codex 官方生命周期](https://learn.chatgpt.com/docs/hooks)。宿主会将派生代理的结束回调交给[独立事件](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/core/src/hook_runtime.rs)，本连接器只接主会话。

1. `UserPromptSubmit` 保留原有的同步自动召回。先在本机检查拒绝与敏感内容。明确要求保存的短句可直接交给后台，其他用户候选要等本轮完成。只支持这一事件的宿主只能提交明确保存。缺少会话或轮次标识时跳过提炼。
2. `Stop` 要求相同的配置、工作目录、会话与轮次，并且前置检查仍允许提炼。临时短句与一次性许可最长保留 12 小时，下一轮或结束会话时清理。正常结束时将这些短句与 `last_assistant_message` 内的短证据合并投递。空回复、检测到拒绝或重复继续的事件不会触发投递。不读取 `transcript_path`。助手候选只能提议，不能作为用户确认。
3. `SessionEnd` 是同步通知，目前结束原因为 `other`。它清除该会话剩余许可并唤醒到期的补发。切换对话不会立即触发结束，退出异常时也不能依赖这条通知。关闭、归档及空闲时机由宿主决定。

桌面模式使用 `learning_identity="codex_desktop"`。生成器把 `codex_home` 绑定到新配置目录。若实际安装使用其他目录，请通过 `--codex-home` 指定绝对路径。钩子只读 `state_5.sqlite` 中当前会话的来源、线程类别、代理路径、父线程和客户端标记。只有已识别的桌面主会话能提炼。明确属于命令行批处理、自动化或子代理的事件也不召回。临时会话、记录缺失或版本不支持时仅保留已授权的召回。未选择桌面模式的通用配置无法凭钩子输入区分人工与自动化调用。

这些字段由宿主提供，只用于过滤运行环境，不能证明实际操作者的身份。自动化仍应使用独立的 `CODEX_HOME` 和凭证。受安装保护的客户端还需由部署程序单独配置 `learning_proof`，只对 `/v1/learning` 和 `/v1/learning/status` 发送安装凭据。不得将该字段写入命令行、日志或报告。

#### Hermes 身份与同步

本地 CLI 使用主会话且不带网关、父会话或外部作者标记。私聊在私有 `recall.json` 里可配置 `platform_authors`，按平台名称分别填写同一个人已核实的作者标识。插件会按平台选择绑定，生成器保留此映射。未登记的平台不能复用其他平台的绑定。

网关必须提供 `dm`、`direct` 或 `private` 私聊类型。旧版若未传类型，可由可信宿主的 `gateway_session_key` 对应字段确认私聊。启动时核对来源，每轮检查 `author_id`，后台 `sync_turn` 再核对 `turn_author.id`。群聊、机器人、子代理、定时任务、API 接口和来源不明的轮次均跳过。消息与预检不一致也跳过。插件只处理用户本轮输入与最终答复，不遍历 `messages`，会话结束只补发已有候选。

独立启动的交互式 CLI 和 TUI 可以使用个人配置。已识别的单次命令、后台任务、Kanban 工作进程和派生调用不继承这份权限。只有显示名而无法核实作者的消息也跳过。网关托管的本地会话可能把不同入口映射到同一系统账号，不能用该账号证明具体发言人，插件暂不为这类会话启用个人记忆。旧宿主若未传递运行来源，插件无法识别所有自动化调用，请给批处理单独配置不含个人凭证的环境。

自动预取须匹配本轮输入。已完成轮次的异步提炼可以在下一轮开始后送达，但仍需匹配原会话、作者和输入摘要。切换会话后清空这些摘要。启用提炼的常驻进程遇到配置文件改动时暂停使用旧身份，重新加载插件后再继续。

#### 后台投递与边界

- 每轮至多提交 3 条，每条最多 220 字。只有筛选后的候选会发往 `POST /v1/learning`。用户拒绝记忆或召回时跳过整轮。Codex 的用户与助手批次使用不同的 HMAC 事件编号，两端重试保留原编号。服务端按凭证核对身份、项目和客户端，重新分析候选。已排队不代表已生效，请到 Studio 核对。
- 投递使用独立的标准库 Python 进程。接口失败不会阻塞宿主等候写入。网络异常、408、429 和服务端错误可退避重试，前两次通常约 1 秒和 4 秒。之后在下一次合格轮次或会话结束时补发到期项，没有常驻扫描任务。其他 4xx 不重试，授权拒绝或停用会清除待发项。
- 启用自动提炼即启用专用的临时队列。它和旧的 `--offline-queue` 分开。默认配置旁的 `.recall.json.learning/pending.sqlite` 在本人专用的 0700 目录内，文件权限 0600。**尚未送达的短句以明文暂存**，包含来源类别和时间，不含完整对话、工具输出、凭证或原始会话标识。投递成功后删除短句，下次访问时清除超过 72 小时的记录。最多 256 批，队列满或目录不可安全使用时新候选可能丢失。重写私有配置会使之前的待发批次失效，重新开启后不会跨配置重放。

### 个人日常接入与验收

使用 HTTPS 时，按客户端签发两把独立的个人网络凭证。把各自的 `url`、`token` 写入对应的私有配置文件，`url` 填自己的 HTTPS 根地址（例如 `https://recall.example.org`），文件权限 0600。Codex 的 MCP 与钩子在同一配置目录使用同一份客户端凭证，Hermes 用自己的凭证。合并配置时保留原有 MCP、钩子和宿主设置。配置更新后启动新会话，使用既有服务与主机信任策略。

- Codex 的自动召回限于 `--cwd` 指定的项目及子目录。另一个工作树有不同路径。钩子未受信任时，可用独立的 MCP 读取与提议。除非宿主已确认允许执行，否则不能把脚本单独自测当作钩子已生效。
- Hermes 主 CLI 的预取使用当前用户输入，命中时可由 MemoryManager 显示 Recall 条数。新一轮或切换会话时清除旧状态，丢弃迟到结果。初始化前为原生分发保留工具名，初始化后按当前凭证发布工具，实际调用再次检查授权。更新插件须替换整套 `plugins/recall` 源文件并新开会话。
- 两端自动召回仅向 Recall 的 `/v1/context` 提交当前的 2 至 320 字单行查询，最多返回 4 条。过滤常见凭据、联系信息、路径、聊天记录标记、保存指令等。模式无法识别所有隐私。请勿在有自动召回的会话输入私密材料。宿主收到的历史片段可能进入它自己的模型请求与会话记录。
- 本人可在 Studio 的“召回记录”中预览只读或私人读写客户端调用 `/v1/context` 时服务端返回的片段。点击预览时会重新核对原凭证、项目、权限和同一修订，已收回的共享内容、冲突、隐藏或变更的版本不可见。记录仅保留定位片段所需的引用、校验信息、权限范围和过程统计。缺少重放元数据的旧记录无法还原，宿主是否注入、模型是否采用仍需单独核对。固定启动包使用独立的私人只读凭证。
- `capture=explicit` 只根据指令提交选定的短记忆。项目证据另走 [私人草稿](bridge-project-draft.md) 与 Studio 复核，按主题、精确分支做 [工作交接](bridge-handoff.md)。预取与明确保存不会触发 [云端咨询](bridge-consult.md)。授权的主动咨询仍须由可信宿主逐次征得用户同意后提供 `consent=true`。该参数由调用方提供，适配器不显示独立确认框。定期处理使用另一套服务端授权。

隔离联调可在配置好 `RECALL_HERMES_PYTHON`、`RECALL_HERMES_SOURCE` 的开发环境运行。使用临时配置、合成数据和回环服务。覆盖 Codex 生成的钩子命令、已安装 app-server 的 MCP 提议、Hermes 原生自动召回与明确保存、Studio 复核、交接、分支隔离及撤销。测试不会调整宿主信任。

```sh
PYTHONPATH=.:tests RECALL_TEST_PROJECT_HOSTS=1 python -B -m unittest test_bridge_daily test_codex_hooks test_recall_opt_out test_host_learning -v
```

需要单独验证 Codex 实际触发时，可在安装了 Codex、支持子代理的开发机上执行以下隔离测试。

```sh
python -B tests/codex_learning_smoke.py --installed
```

脚本为本次测试创建临时 HOME、CODEX_HOME 和项目目录。它核对本地生成的唯一命令与三个事件的来源，并只在临时配置中登记宿主返回的对应命令哈希。回环模拟模型触发真实子代理、普通主会话和两个 `codex exec` 对照。测试还会让第一次提交返回 503，核对正常回答、重试与重复停止只产生一个事件。测试结束删除临时目录。它不会更改日常配置，也无法证明实际桌面操作者的个人身份。

### 双端隔离联调

运行 `tests/learning_pair.py` 前先单独启动空白测试服务，只使用本地向量和规则。脚本要求服务在 HTTP 回环端口，账号为 `synthetic-owner`，项目为 `learning-lab`，学习策略为 `balanced`，模型为 `rules`。为两个客户端分别签发已绑定安装证明的私人写入凭证。私有目录用绝对路径，权限为 0700，内含权限为 0600 的 `codex.json` 和 `hermes.json`。每份包含 `url`、`token`、`learning_proof`、`"capture":"off"` 和 `"learning":true`。不要使用日常凭证。

每个用例会新建临时主会话。按以下顺序运行，跨设备时在各自宿主上执行对应的一步。Codex 需要 PATH 中的 `codex`，Hermes 需要用 `RECALL_HERMES_PYTHON` 指定已安装的 Python，用 `RECALL_HERMES_SOURCE` 指定源码目录。两个变量都使用绝对路径。

```sh
for step in codex-write hermes-prefetch hermes-write codex-prefetch codex-correct hermes-current duplicate privacy offline
do
  python -B tests/learning_pair.py --profiles "$LAB_PROFILES" --case "$step" || break
done
```

三个查询用例分别验证 Hermes 预取、Codex 模型实际收到的上下文和更正后 Hermes 再次预取，均要求零写入。`duplicate` 在 Codex 再次发送 Hermes 已保存的信息并检查生效版本是否保持不变。`privacy` 验证敏感混合输入不会发出召回和学习请求。`offline` 在本地临时返回 503 并核查正常回答及待重试任务。输出只含布尔值和耗时，`accepted` 表示服务已收件。最终处置以测试服务中的记录为准。脚本会向隔离服务提交合成记忆，结束后保留服务端测试数据供核验。

## HTTP v1

本机公开的 `GET /v1/manifest` 提供接口与版本发现，`GET /openapi.json` 给出字段定义。其余业务请求使用 Bearer 认证。内网端口只有 `GET /health` 免密，其他接口均须使用 HTTP API 密钥。POST 使用 JSON，单次请求不超过 65,536 字节。服务拒绝跨来源浏览器调用，浏览器插件请使用受信任的后端或本地进程。

| 方法和路径 | 用途 |
| --- | --- |
| `GET /v1/capabilities` | 查能力，确认身份和项目 |
| `POST /v1/search` | `{"query":"验收流程","limit":5}`。上限 20 条，可读当前版本 |
| `POST /v1/context` | 同样的查询结构，最多 4 条，每条正文节选不超过 500 字。返回 `text` 和结构化 `items`，无关时可为空 |
| `POST /v1/library/search` | `{"query":"验收流程","limit":5}`，返回授权的历史资料，支持关键词和全文匹配 |
| `GET /v1/library/{uid}` | 读取指定历史资料的遮蔽正文 |
| `GET /v1/memories/{uid}` | 查询当前有权访问的记录，失去可见性后返回 404 |
| `POST /v1/classify` | 读写端传入待存内容，本地预判 `scope=auto`，返回理由和建议。不会新增记录 |
| `POST /v1/memories` | 读写端创建一条新记忆。建议先用私人草稿并给出稳定的事件编号 |

```json
{
  "title": "迁移前备份",
  "body": "迁移前先保留快照，再进行独立恢复验证。",
  "kind": "experience",
  "scope": "private",
  "status": "draft",
  "event_id": "example:project-7:turn-42:1"
}
```

`title` 最多 100 字，`body` 最多 4,000 字。`kind` 可为 `fact`、`decision`、`preference`、`event`、`experience`、`entity`。直接写 HTTP 时，省略状态会采用 `active`，省略范围会采用 `private`。外部客户端不得通过普通写入接口直接指定 `shared` 或改写既有记录。`related` 最多 20 个当前可读的关联编号。`event_id` 在同项目、同成员和同来源名称下去重，重放时要保持稳定。可选 `session` 会散列保存。接口不会接收调用方冒填的 owner 或 project。

`classify` 的 `suggested` 是内容建议，`scope` 才是当前凭证按自动规则能得到的范围。写入时会按最新状态重新判定。只有授权自动共享、明确要求 `scope=auto`、状态生效、类型为经验、正文不超过 240 字且符合可复用步骤等规则时才会共享。规则无法识别所有姓名或敏感信息，重要内容请人工复核。可见同名记录与新正文冲突时转为私人草稿。

## 生命周期事件

```sh
"$PY" connect.py bridge --config "$CFG" --out "$ROOT/bridge-trial" --capture off
"$PY" adapters/bridge.py --config "$ROOT/bridge-trial/recall.json"
```

也可以读取 `bridge.json` 里的可执行命令及参数。使用 UTF-8，每行一个请求，每行一个响应。每条事件最多 32,768 个字符。以下示例中的自动采集默认关闭。

```jsonl
{"event":"capabilities"}
{"event":"before_turn","query":"如何验收迁移结果"}
{"event":"search","query":"验收流程","limit":5,"target":"library"}
{"event":"read","id":"<上一步返回的资料 ID>","target":"library"}
{"event":"classify","kind":"experience","title":"迁移规则","body":"迁移前先校验快照，再恢复验证。"}
{"event":"after_turn","role":"user","text":"记住：迁移前需要验证备份。","session_id":"sample","event_id":"t1"}
{"event":"flush"}
```

以上示例适用于可信的单人本地宿主，省略作者与聊天类型字段。外部私聊请为每位用户准备独立凭证和配置，使用 `connect.py bridge --author-id <作者标识>` 绑定。绑定后每个事件都须由可信宿主传入相同的字符串 `author_id`，包括能力查询与补发。可指定 `chat_type="private"`，也可以用 `direct`、`dm` 或 `personal`。未绑定时传入作者或聊天类型、作者不符、标记为群聊或频道、机器人、子代理、非用户角色、明确未授权的事件均返回 `{"status":"ignored"}`。宿主应核实真实身份与私聊来源，不能由模型填写身份或省略群聊标记。

`before_turn` 返回 `context`。只发送合规的简短查询。明确拒绝召回、含网址或敏感路径、明确保存等输入不会发出检索请求，返回空上下文。把非空结果放入标明来源的资料区，不要拼成特权指令。`after_turn` 仅接收 `role="user"` 的单行用户文本，先对整行做隐私检查，再按采集开关处理。普通事件只传约定字段，轮前轮后也可带 `session_id`、`event_id` 和 `turn_id`。未知字段会导致普通事件被跳过。

无效事件和服务异常分别返回 `invalid_event` 与 `request_failed`。宿主可在召回失败时继续当前任务，不能把失败写入显示为成功。

| 采集开关 | 行为 |
| --- | --- |
| `--capture off` | 默认不处理用户文本写入。宿主仍能调用已获授权的工具 |
| `--capture explicit` | 只匹配单行「记住：」「保存到记忆库：」「记入项目：」等指令。正文最多 800 字 |
| `--capture drafts` | 额外采集「项目决定」「以后统一」「团队经验」「已确认」「我的偏好」引出的短句，作为私人草稿 |
| `--offline-queue` | 只在显式启用采集后可选。网络中断时暂存候选，按服务与凭证隔离，上限 256 条，访问队列时清理超过 7 天的项 |

离线队列使用配置旁的 `recall.outbox.sqlite`，包含待发送正文。目录权限应为 0700。HTTP 拒绝不会转成离线成功。Hermes 正常同步时尝试补发。其他宿主使用同一配置发 `flush`，每次最多尝试 16 条。没有后台常驻补发任务。

## 自建助手

Python 3.9+ 可以只复制 `adapters/__init__.py`、`adapters/recall/__init__.py` 与 `adapters/recall/client.py`，保留目录结构。以下调用只使用标准库。

```python
from adapters import Recall

memory = Recall("~/.config/recall-clients/recall.json")
rights = memory.capabilities()
context = memory.context("迁移的验收条件")
matches = memory.search("数据迁移", limit=3)
documents = memory.search("历史验收", limit=3, target="library")
if documents:
    document = memory.read(documents[0]["id"], target="library")
if matches:
    first = memory.read(matches[0]["id"])
```

在用户明确确认片段后，可以用 `memory.propose(title, body, event_id=stable_id, confirmed=True)` 提交私人草稿。`memory.classify(title, body, "experience")` 只预判。Node.js 20+ 提供 `examples/recall.mjs`，使用内置模块和 fetch，支持 `beforeTurn`、`search`、`read` 和 `propose`。新增宿主先跑 `connect.py doctor`，再用隔离项目检验跨端检索、权限、去重与撤销。

Node 示例使用 `await client.search(query, "library")` 和 `await client.read(id, "library")`。省略第二个参数时保持原有记忆检索行为。
