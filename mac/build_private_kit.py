"""Reproducible layout for a single invited Mac. Secrets are supplied as private files."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import secrets
import subprocess
import sys
import tempfile

MAC = Path(__file__).resolve().parent
sys.path.insert(0, str(MAC.parent))
sys.path.insert(0, str(MAC))
from deploy_config import studio_origin
from codex_setup import FILES, SetupError, atomic, dump, need, private, read

COMMANDS = {"安装": "", "检查连接": "--check", "关闭自动记忆": "--disable"}


def launcher(action):
    return f'''#!/bin/zsh
set -eu
umask 077
unset PYTHONPATH PYTHONHOME
cd "${{0:A:h}}"
if ! /usr/bin/python3 -I -B -S "$PWD/工具/install_private.py" {action}; then
  print -u2 "未完成。请检查上方提示，原配置或备份仍在本机。"
  exit 1
fi
'''


def bundle(src, out, origin=None):
    """Copy a fixed allowlist. Never package arbitrary contents of a secrets directory."""
    try:
        origin = studio_origin(origin)
    except ValueError as exc:
        raise SetupError(str(exc)) from exc
    private(src)
    private(out)
    meta = json.loads(read(src / "identity.json") or "{}")
    keys = {"member", "project", "client", "display", "probe"}
    need(set(meta) == keys and all(isinstance(v, str) and v.isprintable() and
         0 < len(v.strip()) <= 180 for v in meta.values()), "安装身份或探测问题不完整。")
    key = (read(src / "Recall.key") or "").strip()
    invitation = (read(src / "activation.code") or "").strip()
    need(re.fullmatch(r"rka_[a-zA-Z0-9_-]{44}", key) and re.fullmatch(r"[a-f0-9]{64}", invitation),
         "需要独立的网络凭据和一次性邀请。")
    tools = out / "工具"
    tools.mkdir(mode=0o700)
    for name in FILES:
        target = tools / name
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic(target, read(MAC.parent / name))
    for name in ("codex_setup.py", "install_private.py"):
        atomic(tools / name, read(MAC / name))
    atomic(tools / "deploy_config.py", read(MAC.parent / "deploy_config.py"))
    atomic(tools / "studio.origin", origin + "\n")
    atomic(tools / "identity.json", dump(meta))
    atomic(tools / "v2.md", read(src / "v2.md") or "")
    atomic(tools / "Recall.key", key + "\n")
    atomic(tools / "activation.code", invitation + "\n")
    for name, action in COMMANDS.items():
        script = out / (name + ".command")
        atomic(script, launcher(action), 0o700)
        subprocess.run(["/bin/zsh", "-n", str(script)], check=True)
    atomic(out / "使用说明.md", f"""# EternityX 0.99 Beta Mac 接入工具

此包仅供{meta['display']}本人使用，连接 {origin} 上的「{meta['project']}」。安装或升级前请先打开桌面版 Codex。使用本人 macOS 账户，需可用的 Python 3.9 或更新版本。如果系统提示安装开发工具，请先完成安装。

1. 双击「安装.command」。若已安装第二版，可直接升级。程序会保留其他 MCP、钩子、工作目录和非 Recall 规则。
2. 默认选择「仅召回」。本人明确选择「开启自动记忆」后，才启用绑定本机的独立写入授权。新设备首次开启须有有效邀请。
3. 核对并确认信任本次命令。仅召回使用 UserPromptSubmit，自动记忆还使用 Stop 和 SessionEnd。出现其他身份或手动改动时会停止，避免覆盖。
4. 等待身份核验、MCP 检索与读回、目录范围及钩子信任检查完成。在已授权目录开启新对话。首次未指定目录时默认使用 Documents/Recall Projects。可用「检查连接.command」复验。
5. 「关闭自动记忆.command」需联网，可停用本机自动写入并保留召回。若离线，请先退出相关对话，联网后再停用。已生效的记忆需要在本人空间单独撤销。重新运行安装程序可以选择恢复。

## 数据如何使用

问题只在已授权范围内发给 EternityX 检索。本人同意自动记忆后，桌面主对话只提交筛选过的短句。明确保存和高置信度确认可生效，冲突和助手经验留待本人审核。默认使用本地规则。一次请求可明确说「本轮不要记忆」或「本轮不要召回」。不扫描旧会话，子代理和自动任务不继承本人写入权限。

仅召回不附带 Git 分支。本人开启自动记忆并配对后，获准目录中的检索和项目进展可附带通过检查的当前 Git 分支名，用来区分不同分支。请勿把私密信息写进分支名。普通偏好不绑定分支。不会为此上传整段对话、本机目录、远程仓库地址或项目凭据。分支不明确时会跳过受影响的进展，离线重试保留采集时的分支。

开启自动记忆时，已有的召回或授权检查会附带处理次数和积压数量，便于排查漏记。统计里没有对话正文、目录、会话标识或凭据。若上一轮只返回了一条相关决定，连接器最多保留 5 分钟的单次引用，辅助核对紧接着的明确纠正。

重试内容只在本机私人目录中短暂保存。超过 72 小时不再发送，下次运行时清理。安装前的变动文件会在 Codex 目录下的 recall-backups 留下私人副本。检查失败时按原内容回滚，与其他程序同时改动的文件会保留供手动核对。工具不会改动系统权限。

镜像内含专属凭据。请勿共享镜像、截屏凭据或把安装日志发给第三方。安装后可推出镜像，请与解锁密码分开保管。
""")
    atomic(out / "请AI安装.md", """# 协助本人安装

请先确认操作者正是该包标明的本人。使用本机图形会话运行「安装.command」，让本人选择仅召回或开启自动记忆，并逐项确认信任。不要模拟按钮点击、代替本人同意、复制或显示凭据。安装结果只报告身份核验、MCP 读回、钩子信任、本人选择的开关状态与备份位置。请勿用私人资料作写入测试。
""")


def image_info(path):
    data = subprocess.check_output(["/usr/bin/hdiutil", "isencrypted", "-plist", str(path)])
    return plistlib.loads(data).get("encrypted") is True


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def matches(original, restored):
    checked = 0
    for path in original.rglob("*"):
        if not path.is_file():
            continue
        copy = restored / path.relative_to(original)
        need(not copy.is_symlink() and copy.is_file() and digest(path) == digest(copy), "镜像内容读回不一致。")
        if path.suffix == ".command":
            need(os.access(copy, os.X_OK), "快捷方式没有执行权限。")
        checked += 1
    return checked


def build(src, dest, password_file):
    """Build and mount a new image before placing it at the delivery path."""
    need(dest.suffix == ".dmg" and not dest.is_symlink() and not dest.exists(), "请选择新的镜像文件。")
    private(dest.parent)
    private(password_file.parent)
    need(not password_file.is_symlink() and not password_file.exists() and
         not password_file.resolve().is_relative_to(dest.parent.resolve()), "解锁文件需单独保管，不能覆盖旧文件。")
    password = secrets.token_urlsafe(24)
    secret = (password + "\0").encode()
    hdi = "/usr/bin/hdiutil"
    with tempfile.TemporaryDirectory(prefix="recall-kit-") as folder:
        work = Path(folder)
        srcdir, mount = work / "kit", work / "readback"
        srcdir.mkdir(0o700)
        mount.mkdir(0o700)
        bundle(src, srcdir)
        with tempfile.TemporaryDirectory(prefix=".building-", dir=dest.parent) as temporary:
            img = Path(temporary) / "kit.dmg"
            subprocess.run([hdi, "create", "-quiet", "-format", "UDZO", "-encryption", "AES-256",
                            "-volname", "EternityX 0.99 Beta", "-srcfolder", str(srcdir), "-stdinpass", str(img)],
                           check=True, input=secret)
            need(image_info(img), "镜像未加密。")
            subprocess.run([hdi, "verify", "-quiet", "-stdinpass", str(img)], check=True, input=secret)
            subprocess.run([hdi, "attach", "-readonly", "-nobrowse", "-quiet", "-mountpoint",
                            str(mount), "-stdinpass", str(img)], check=True, input=secret)
            try:
                verified = matches(srcdir, mount)
                subprocess.run(["/usr/bin/python3", "-IBS", str(mount / "工具/install_private.py"), "--help"],
                               stdout=subprocess.DEVNULL, check=True)
            finally:
                subprocess.run([hdi, "detach", "-quiet", str(mount)], check=True)
            with password_file.open("x") as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(password + "\n")
                out.flush()
                os.fsync(out.fileno())
            need(password_file.read_text().strip() == password, "解锁文件读回失败。")
            os.chmod(img, 0o600)
            os.link(img, dest)
    return verified


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("private_inputs", "image", "separate_password_file"):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    count = build(args.private_inputs, args.image, args.separate_password_file)
    print(f"加密镜像已通过挂载、程序加载和 {count} 个文件读回验证。")


if __name__ == "__main__":
    try:
        main()
    except SetupError as error:
        sys.exit(str(error))
