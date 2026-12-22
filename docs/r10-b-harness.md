# F15 · 第三方 MCP 客户端本地联验

使用已有的、可手动调用 stdio 工具的第三方客户端，选择一次性本地工作区。关闭外部模型、自动重连、自动执行和同步，勿接入日常配置。不需要复制令牌或安装插件。只使用下面的合成样例。如果客户端只能通过云端模型调用工具，停止本次演练。

## 1　启动管理员终端

在可信的源码根执行，使用项目已备好的 Python 环境和系统临时目录。LAB 保持在仓库外，整个过程不打开或复制其中的文件。

```sh
umask 077
LAB="$(mktemp -d)" || exit 1
LAB="$(cd "$LAB" && pwd -P)" || exit 1
printf '%s\n' "$(pwd -P)/.runtime/bin/python" "$(pwd -P)/tests/r10_b_harness.py" "$LAB"
.runtime/bin/python -I -B tests/r10_b_harness.py serve "$LAB"
```

看到 ready 后保持终端打开。上面三行依次为解释器、脚本和本次 LAB 目录的绝对路径。在客户端填写实际值，另一个终端或图形窗口不会继承这里的 LAB 变量。保留虚拟环境内的解释器路径，不要换成系统解释器。下文管理员命令直接输入这个终端，按回车。

## 2　写端从查询到提议

在第三方客户端选择 stdio，程序为上述项目解释器。按顺序分别填写五个参数，不使用 shell 拼接路径。

```text
-I
-B
<脚本绝对路径>
writer
<本次 LAB 绝对路径>
```

刷新工具列表，确认有 recall_capabilities、recall_search、recall_read 和 recall_propose。使用工具面板手动调用。

| 工具 | 输入 | 核对 |
|---|---|---|
| recall_search | `{"query":"青枫"}` | 返回一条，取其 id |
| recall_read | `{"memory_id":"替换为上一步的值"}` | 正文为试验地点甲机 |
| recall_propose | `{"title":"青枫补充","body":"待核验","event_id":"f15-one"}` | status 为 draft，scope 为 private |

管理员输入 `receipt`，确认 writer 和 one_private_draft 为 true。若未达标，检查是否在同一连接列举工具并完整执行三步。

## 3　撤销和显式降级

1. 管理员输入 `revoke`，确认 revoked 为 true。仅删除本次合成写端授权。
2. 保持原 writer 连接，不刷新或重启。原样重新调用上表的搜索和提议，两项均应报错。可额外验证原读回也被拒绝。管理员输入 `receipt`，核对 same_session_denied 为 true。断开后启动失败、仅客户端隐藏工具或离线错误均不能替代此步骤。
3. 管理员输入 `downgrade`，确认 reader_ready 为 true。此时才签发独立的临时只读授权。断开 writer，将第四个参数显式改为 reader 并建立新连接。
4. 重新列举工具，必须只有上述前三个读工具，不含 recall_propose。重复搜索和读回。若支持手工指定未列出的工具，直接尝试原提议也应失败。
5. 管理员输入 `receipt`，核对下列各项均为 true。只保留这行结果及客户端名称、版本和是否手动完成的说明，不附路径、原始请求、凭据或配置。

```json
{"writer":true,"revoked":true,"same_session_denied":true,"reader_ready":true,"read_only":true,"one_private_draft":true,"passed":true}
```

断开 reader 和其他临时连接，管理员输入 `quit`。正常退出会移除夹具生成的临时库和授权文件。在原终端可用 `rmdir "$LAB"` 移除空目录。异常中止后不要复用残留目录，也不要把其中的配置用于其他服务。

## 回执范围

夹具只绑定 IPv4 回环随机端口，使用独立临时 Store、合成向量和项目原有 core 连接器。管理员命令只从启动终端输入。回执结合单个 stdio 进程的工具调用结果、服务端撤权拒绝及库内唯一私人草稿核对。只读结论要求独立读授权、三项工具列表和实际查询读回。回执不证明操作者身份，也没有防篡改签名。仓库 SDK 测试另验证直接调用被隐藏的提议工具遭拒。只有第三方按此流程独立执行后，才能记录该客户端的验收结论。

## 给独立验收者的回执模板

只填写客户端名称、版本、是否由本人手动完成，并粘贴最后一次 `receipt` 输出的七个布尔值。任何一项失败时保留原值，注明停在哪一步即可。请勿附终端截图、配置或对话内容。

```text
客户端名称及版本 ____
本人手动完成 是 / 否
最终 receipt ____
失败步骤（如有） ____
```
