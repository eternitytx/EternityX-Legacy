"""Render the two private, copy-once device setup formats. No I/O or logging."""

import json
import re
from urllib.parse import urlsplit


def guide(base, token):
    """Only the issuing owner may receive these values. Only the private JSON contains the root key."""
    if not isinstance(token, str) or not re.fullmatch(r"rka_[A-Za-z0-9_-]{44}", token):
        raise ValueError("设备密钥格式无效")
    if not isinstance(base, str) or not re.fullmatch(
        r"(?:https://[A-Za-z0-9.-]+|http://127\.0\.0\.1)(?::[0-9]{1,5})?/?", base
    ):
        raise ValueError("需要 HTTPS 服务根地址")
    try:
        url = urlsplit(base)
        if not url.hostname or url.port == 0:
            raise ValueError
    except ValueError:
        raise ValueError("需要 HTTPS 服务根地址") from None
    base = base.removesuffix("/")
    config = json.dumps(
        dict(url=base, key=token, channel="mcp", program="MCP", agent=""),
        ensure_ascii=False, indent=2,
    )
    prompt = (f"请按 {base}/connect.md 为当前客户端接入 EternityX（原 Recall）远程 MCP，"
              "保留已有身份和授权，在本人确认的范围内配置自动记忆并验证，密钥只在本机输入。")
    return dict(prompt=prompt, config=config)


def instructions(base):
    """Public, static guidance. Never include a grant, user or workspace."""
    return f"""# EternityX · 恒忆

EternityX 原名 Recall。现有 MCP 服务名 `recall`、工具前缀 `recall_` 和本地配置路径保持不变。请沿用已有连接，避免重复安装。

服务地址为 `{base}`，远程 MCP 地址为 `{base}/mcp`。只使用本人确认的域名和设备。回环地址只适用于服务本机。不得将密钥、设备 JSON 或会话内容粘贴到聊天中。

## 一次性授权码接入

若提示词带一次性授权码，执行本节，跳过下方长期密钥流程。只在本人授权的新配置中安装，已有 Recall 连接时先核对身份，不覆盖。授权码有效 10 分钟，每个客户端单独生成，关闭配对窗口、重新生成或服务重启后请重新申请。

1. 只从用户指定的同一服务下载。用 Python 在内存中将授权码作为 Bearer 请求头，GET `{base}/v1/device-kit.zip`，校验证书并禁止重定向。不要把授权码放进 URL、命令行参数、文件或日志。核对提示词中的 SHA256 后在私人临时目录安全解压，拒绝路径穿越、重复项和符号链接。
2. 核对代码后使用 Python 3.11 以上执行下列对应命令。通过私密标准输入传入授权码，不要再次索取密钥。仅为本人确认的工作目录启用自动记忆。
   - Codex 使用 `python3 device_setup.py --pair --remote --url {base} --channel codex --program Codex --cwd "已获授权的绝对目录"`，替换占位目录。
   - Hermes 使用 `python3 device_setup.py --pair --remote --url {base} --channel hermes --program Hermes`，使用安装回执中的独立 HERMES_HOME。
3. 保持安装进程运行，立即将其显示的 6 位确认码告知本人。由本人回到原 Studio 核对身份和设备并输入确认码，不替本人操作。若账号、空间或设备不符，取消并重新申请。
4. 等待成功回执，重新加载连接。Codex 的 Hook 由本人核对并信任。用 recall_capabilities 核对身份和权限。不要读取本地凭据文件、打印令牌或用真实记忆试写。若授权后安装失败，请本人在 Studio 撤销刚生成的连接后再试。

## 原设备密钥接入

1. 识别当前客户端和当前用户配置。只配置用户指定的客户端。检查是否已有 Recall 连接、Hook 或原生插件。已有接入时保留身份、授权目录、离线队列和其他服务，先备份。已有不同身份或自定义配置时停止覆盖。无需管理员权限。
2. 新设备请本人登录同一服务的 Studio，在设备管理生成本设备专用密钥，点击“下载安装包”。仅使用这个来源的安装包。也可从本地可信终端通过带设备授权的 GET `{base}/v1/device-kit.zip` 获取，禁止重定向。密钥只允许本人在本机无回显输入，禁止出现在命令行、提示词和日志中。
3. 在仅本人可读的临时目录核对 ZIP，拒绝绝对路径、路径穿越、重复项及符号链接，核对安装脚本。使用 Python 3.11 以上和下列匹配命令，由本人在独立终端输入设备密钥。未确认自动记忆或工作范围时不要启动完整安装。不要让助手代读密钥或关闭安全检查。
4. Codex 使用 `python3 device_setup.py --remote --url {base} --channel codex --program Codex --cwd "已获授权的绝对工作目录"`。将占位符换成真实目录，多个目录可重复指定。需要支持 http_headers_helper 的 Codex。让本人核对并信任 Hook，勿代为授信。
5. Hermes 使用 `python3 device_setup.py --remote --url {base} --channel hermes --program Hermes`。新设备使用输出的独立 HERMES_HOME 启动，不覆盖已有个人配置。原生插件负责自动召回和提炼，MCP 只补充能力查询和私人草稿提议。不要再添加第二份连接。
6. 刷新客户端后核对 recall_capabilities 的实际身份、读写权限与工具列表，再检查 Hook 信任或原生插件状态。只有获准的隔离环境可以提交合成草稿，禁止以真实私人数据试写。报告生效项及待确认项。未实际验证的自动采集不要声称已启用。

安装失败时先核对本次备份和权限，不要重复签发。卸载时只移除本次连接和对应的本地组件，保留原配置和队列，按需由本人在 Studio 撤销设备。
"""
