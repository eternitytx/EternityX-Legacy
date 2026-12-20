# 可选的 HTTPS 管理与网络接入

本机或容器首次启动请看[快速开始](quickstart.md)。以下说明适用于服务端已采用 macOS 版本目录、使用实体局域网接口和独立 HTTPS 反向代理的部署。默认本机入口绑定回环地址，不能直接用公网域名替代。普通本机使用无须执行以下步骤。

## 服务端准备

1. 确认 `RECALL_PROFILE` 指向当前服务实例，已有 `Recall/config/studio.json` 操作员绑定及 Vault。通过服务账户在激活 Python 环境的源码根目录执行 `python -B web_access.py --init` 准备首次配对。已有管理口令时使用 `python -B web_access.py --check` 核对状态。
2. 将网络配置保存在实例的 `Recall/config/http.json`，由服务账户持有，权限 `0600`。启动服务时令 `RECALL_HTTP_CONFIG` 指向该文件的绝对路径。仅开放网络 API 时可省略 `studio`，无需进行网页登录配对。
3. 下方是配置结构。先替换占位符，`interface` 填实际的 `en` 加数字的网卡名，`clients` 填获准直连的私网 IPv4 地址或 CIDR。`proxy` 必须是列表范围内的单个私网 IPv4 地址，填写代理连接服务端时实际使用的源地址。`origin` 填完整的 HTTPS 来源，包括非默认端口，无路径、查询参数或结尾斜杠。

```json
{
  "interface": "<网卡名>",
  "port": 19745,
  "clients": ["<反向代理的私网 IPv4>"],
  "studio": {
    "origin": "https://recall.example.org",
    "proxy": "<反向代理的私网 IPv4>"
  }
}
```

## 反向代理

- 将域名根路径代理到网络接口，原样保留 `/`、`/studio/…`、静态资源、`/v1/…`、`/mcp`、`/openapi.json` 和 `/health`。上游地址末尾不要加 `/v1`。
- 将上游 Host 固定为 `origin` 中的域名与端口，保留客户端 Origin、Cookie、授权头、Content-Type、Accept 和 MCP 所需请求头。传递 `X-Forwarded-Proto` 时值须为 `https`。服务按 TCP 对端核实代理，客户端转发头不能替代实际源地址。
- 为外部入口配置有效证书并保护代理到服务端的链路。上游使用 HTTP/1.1，完整转发 JSON 和 Content-Length，避免压缩或分块请求。禁止缓存记忆和授权结果，日志中排除授权头、Cookie、请求体和响应体。
- 在可信设备访问 `/health`，再用独立网络密钥检查 [HTTP 能力查询](http.md)。若页面不可用，核对代理实际源地址、Host 和来源配置。网络管理页面与 API 使用不同凭证。

## 在受信任的 Mac 上完成首次设置

以下命令要求已核验远程 SSH 主机密钥、可非交互登录，并且远端实例的 `Recall/current` 和 `Recall/runtime` 已正确安装。将域名与 SSH 别名替换为自己的配置。

```sh
export RECALL_STUDIO_ORIGIN='https://recall.example.org'
export RECALL_SSH_HOST='your-ssh-alias'
export RECALL_REMOTE_PROFILE='~/Library/Application Support/Recall Beta'
mac/install-studio-key --install
mac/install-studio-key --verify
"$HOME/Library/Application Support/Recall Beta Bridge/StudioSetup-beta1" --open
```

`RECALL_REMOTE_PROFILE` 使用远端的绝对路径或以 `~/` 开头的路径。使用单引号可保留远端的主目录标记。配对助手需使用自己的 HTTPS 来源。核对浏览器地址后设置管理口令。也可改用 `--code`，在另一台设备上打开同一管理页并输入一次性设置码。请勿向他人提供设置码、配对材料或管理口令。

## 登录与恢复

使用本人账号及口令登录管理页面。完成操作后通过账户菜单退出。已有成员可按页面提示，使用自己的已配对配置验证身份。若管理者忘记口令，可用服务账户在受信任的交互终端中执行 `python -B web_access.py --recover`，按提示输入并确认新口令。该操作仅适用于已设置口令的实例，旧网页登录会话将失效。客户端 API 密钥需另行管理。
