"""Interactive local setup for a dedicated credential downloaded from Studio."""

import asyncio
import os
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from adapters import Recall
from connect import doctor, provision

CLIENTS = Path.home() / "Library/Application Support/Recall Beta Clients"


def select_path(folder=False):
    prompt = (
        "选择此 Codex 连接器唯一适用的项目目录" if folder else "选择从 EternityX Studio 下载的 recall.json"
    )
    script = (
        "POSIX path of (choose " + ("folder" if folder else "file") + ' with prompt "' + prompt + '")'
    )
    reply = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True)
    if reply.returncode:
        raise RuntimeError("已取消选择")
    return Path(reply.stdout.strip())


def ask(question, options):
    print("\n" + question)
    for i, text in enumerate(options, start=1):
        print(f"  {i}  {text}")
    while True:
        reply = input("输入序号，回车选第 1 项  ").strip() or "1"
        if reply.isdecimal() and 1 <= int(reply) <= len(options):
            return int(reply) - 1


def configuration(file, app_url):
    import json

    if (
        file.is_symlink()
        or not file.is_file()
        or file.stat().st_uid != os.geteuid()
        or file.stat().st_size > 4096
        or file.stat().st_nlink != 1
    ):
        raise RuntimeError("请选择当前账户拥有的独立 JSON 凭证文件")
    data = json.loads(file.read_text())
    if (
        not isinstance(data, dict)
        or data.get("url") not in (app_url, app_url.replace("127.0.0.1", "localhost"))
        or not isinstance(data.get("token"), str)
        or len(data["token"]) != 48
    ):
        raise RuntimeError("文件不是当前服务签发的客户端配置")
    if set(data) - {"url", "token", "capture"} or data.get("capture", "off") != "off":
        raise RuntimeError("请选择 Studio 下载的原始凭证")
    file.chmod(0o600)
    return Recall(file)


def guided():
    """Never edit a default client, shell profile, trust database, or existing profile."""
    from preview import URL

    print("请先在 Studio 的「接入客户端」中生成并下载专用凭证。")
    file = select_path()
    configuration(file, URL)
    print("正在检查 REST、MCP 本地进程和 Streamable HTTP 连接…")
    try:
        rights = asyncio.run(doctor(file))["rest"]
    except Exception:
        raise RuntimeError("凭证无效或连接检查未通过，请检查 Studio 中的授权") from None
    label = "读写" if rights["access"] == "write" else "只读"
    scope = "含本人记忆" if rights["private"] else "仅项目共享"
    print(f"项目「{rights['project']}」 · {rights['member']} · {rights['client']} · {label} · {scope}")
    if rights["auto_share"]:
        print("此授权允许符合规则的短篇经验自动共享。")
    kind = ("mcp", "codex", "hermes", "bridge")[
        ask(
            "选择要生成的配置",
            [
                "通用 MCP 客户端（适合 Qoder 等，也可与已有插件并存）",
                "Codex 独立配置（MCP，可另加项目钩子）",
                "Hermes 独立记忆插件配置（保留现有提供方）",
                "自建助手事件脚本（JSONL）",
            ],
        )
    ]
    cwd = None
    if kind == "codex" and ask(
        "是否接入项目钩子", ["只启用 MCP 工具", "选择单个项目目录，生成 UserPromptSubmit 钩子"]
    ):
        cwd = select_path(True)
    capture = "off"
    offline = False
    if rights["access"] == "write" and (kind in ("bridge", "hermes") or cwd):
        capture = ("off", "explicit", "drafts")[
            ask(
                "允许保存哪些用户内容",
                [
                    "关闭自动采集",
                    "只处理以「记住：」等开头的明确指令",
                    "处理明确指令，并将符合规则的决定、偏好等短句放入私人草稿",
                ],
            )
        ]
        if capture != "off":
            offline = bool(
                ask(
                    "服务离线时",
                    ["不缓存", "本机临时保留待发送内容，最多 256 条，访问队列时清理超过 7 天的记录"],
                )
            )
    name = "recall-" + kind + "-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    root = CLIENTS / name
    named = False
    if kind == "hermes":
        named = bool(
            ask(
                "Hermes 配置保存位置",
                ["先生成独立配置包，不加入现有 Hermes", "新增本机 Hermes 命名配置，不切换默认配置"],
            )
        )
        if named:
            root = Path.home() / ".hermes/profiles" / name
    provision(root, file, kind, cwd, capture=capture, offline_queue=offline)
    print("\n配置已生成。原下载文件也含密钥，请妥善保管。")
    print(root)
    q = shlex.quote(str(root))
    if kind == "codex":
        print("在终端中使用独立环境启动，首次使用可能需要单独登录。")
        print("CODEX_HOME=" + q + " codex")
        if cwd:
            print("要使用自动召回，请进入 /hooks 核对项目目录和命令后手动信任。")
    elif kind == "hermes":
        if named:
            print("检查新配置是否可用，再按需配置独立的模型和账号。")
            print("hermes -p " + name + " memory status")
        else:
            print("配置包包含 config.yaml、recall.json 和 plugins/recall，供独立 Hermes profile 使用。")
    elif kind == "mcp":
        print(
            "在客户端的 MCP 设置里导入 mcp.json，或填写其中的 command 和 args。另附 Hermes YAML 和 Codex TOML 片段，可按需合并。"
        )
    else:
        print("按 bridge.json 中的 command 与 args 启动，使用 UTF-8 JSONL 交换事件。")
    subprocess.run(["/usr/bin/open", str(root)], check=False)
    if sys.stdin.isatty():
        input("\n按回车结束  ")
