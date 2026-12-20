# 模型连接与凭据轮换

本地检索不需要云端密钥。需要使用云端能力时，先确定任务、可发送的资料和预算，再配置对应角色。通过网页添加兼容 API 或连接 ChatGPT 的步骤见 [Studio 模型接入](studio-automation.md)。下文说明服务端预设角色。

| 角色 | 地址变量 | 模型变量 | 默认地址 | 默认模型 ID |
| --- | --- | --- | --- | --- |
| Flash | `RECALL_FLASH_URL` | `RECALL_FLASH_MODEL` | `https://api.deepseek.com/chat/completions` | `deepseek-chat` |
| Astra | `RECALL_ASTRA_URL` | `RECALL_ASTRA_MODEL` | `https://api.openai.com/v1/responses` | `gpt-6.3-astra` |

这些是配置默认值，模型是否可用取决于服务商与账号权限。自定义地址须使用 HTTPS 且与角色协议匹配，不能包含凭据或查询参数。预设角色需使用不同地址和模型 ID，同一模型兼任多个角色时请通过 Studio 配置。安装时和启动服务时使用相同的实例根目录、地址和模型标识。预设角色变量使用完整接口地址，Studio 添加连接时按表单提示填写根地址。

## 安装或轮换

新实例应先绑定需要的预设角色。全局任务会核对角色与原始授权，单独在网页添加兼容 API 不会启用未绑定的角色。Flash 使用 Chat Completions 和 JSON 对象输出，Astra 使用 Responses、推理参数和结构化输出。请用账号实际支持的模型标识，预设角色要求响应中的模型名与配置一致。

在 macOS 上按[运行说明](operations.md)激活环境。如果自定义过预设地址或模型，请在同一终端导出相应变量。Docker 用户可在项目目录运行以下命令，按需选择角色。

```sh
docker compose exec recall python -B agent_config.py flash
docker compose exec recall python -B agent_config.py astra
docker compose restart recall
```

以运行服务的账户在源码目录激活 Python 环境，核对 `RECALL_PROFILE` 后按需执行一条命令。核对终端显示的地址、角色及模型标识，仅在受信任终端的隐藏输入提示中粘贴凭据。不要将凭据写入命令参数、脚本、环境变量或聊天。

```sh
python -B agent_config.py flash
python -B agent_config.py astra
```

安装步骤将凭据加密保存并绑定到服务地址和模型，不会发出验证请求。变更地址、模型或密钥时，重新绑定相关角色并让服务重新加载配置。若要停用旧密钥，还需在供应商处撤销。使用 Studio 的连接测试可能产生实际费用。

## 检查授权

`${RECALL_PROFILE}/Recall/config/agent.json` 存放签名引用，文件权限应为 `0600`。请勿手动编辑或跨实例复制。配置、密文或授权无法核实时，暂停相关任务并检查[密钥引用](keys.md)与服务进程读取的实例路径。密钥绑定和任务授权相互独立。启用自动处理前请逐项核对[来源与任务范围](studio-settings.md)，随后从[记忆管家](agent.md)检查实际返回模型、用量和失败原因。
