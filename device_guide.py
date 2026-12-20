"""Render the two private, copy-once device setup formats. No I/O or logging."""

import json
import re
from urllib.parse import urlsplit


def guide(base, token):
    """Only the issuing owner may receive these values. Both contain the root key."""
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
    verification = "验证 HTTPS 证书，" if url.scheme == "https" else "此地址仅可在 Recall 服务所在设备本机使用，"
    config = json.dumps(
        dict(url=base, key=token, channel="mcp", program="MCP", agent=""),
        ensure_ascii=False, indent=2,
    )
    prompt = f"""请在当前设备上为我接入 Recall，完成安装和验证。只使用我在本机授权的客户端。

服务根地址为 {base}
本设备根密钥为 {token}

这段提示含密钥，仅供本次私密接入。不要复述或记忆密钥，不要把它放入工程、命令行参数、环境变量、历史、日志、截图、工具输出或其他服务。若无法隐蔽传入，请让我在本机无回显输入，切勿把密钥拼入脚本。不要索取管理员权限。

1. 用 python3 创建仅当前账户可访问的临时目录（0700），在进程内以 GET {base}/v1/device-kit.zip 自动下载安装包。请求头使用 Authorization: Bearer 后跟上面的设备根密钥。{verification}拒绝重定向、错误响应和无效 ZIP。用 python3 的 zipfile 检查并解压到该目录，拒绝绝对路径、路径穿越和符号链接。
2. 在解压目录运行以下命令。使用 Python 3.10 或更高版本。按实际客户端将通道替换成 codex、hermes 或 mcp 中的一项，填写真实程序名称，有明确 Agent 名称时才附加 --agent。不要原样执行占位符。
python3 device_setup.py --url {base} --channel codex|hermes|mcp --program 名称 [--agent 名称]
仅通过私密 stdin 将根密钥交给脚本。Codex 可重复加 --cwd 指定本人授权的工作目录，默认 ~/Documents/Recall Projects，按客户端提示信任钩子。Hermes 使用脚本提示的独立 HERMES_HOME，确认已加载 recall 原生记忆插件，不覆盖已有身份或配置。轮换密钥请沿用原通道和程序名。每个客户端单独接入，复用本机安装标识。根密钥只用于下载和 POST /v1/device/connect，后续请求只用脚本保管的派生密钥。设备信息只作展示，不凭设备或程序名推断用户。沿用本人当前空间已开启的功能，尊重已关闭项，不开共享、不扩大权限。通用 MCP 不伪造轮末学习回调。
3. 只提取脚本输出的无密钥 stdio 配置。先备份原客户端设置，再合并 Recall 条目，保留其他 MCP 服务、钩子和用户自定义项。确认配置指向持久安装位置，不能依赖临时目录。重载客户端，验证 stdio 启动、MCP 初始化和工具列表，不读取或写入私人记忆。失败时撤销本次配置变更，清理临时包，仅报告脱敏结果。
另附的设备连接 JSON 是通用 MCP 的可选安装输入。仅在手动配置 adapters/device_mcp.py --config 时保存到工程外本人私有文件（0600），保留文件供每次启动使用。它含根密钥，不能直接当作 stdio 配置，也不要重复安装。"""
    return dict(prompt=prompt, config=config)
