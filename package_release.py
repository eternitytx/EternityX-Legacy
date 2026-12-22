"""Package a clean source checkout and the local macOS shortcuts. No data or runtime files."""

import argparse
import hashlib
import os
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VERSION = "0.99.0-beta.1"
DISPLAY = "EternityX 0.99 Beta"
SHORTCUTS = {
    "打开 EternityX.command": "open",
    "接入客户端.command": "setup",
    "关闭 EternityX.command": "stop",
    "添加密钥.command": "add-key",
    "复制 API 密钥.command": "copy-api-key",
    "首次设置管理口令.command": "first-password",
    "查看首次设置码.command": "show-code",
    "打开外网管理.command": "studio-web",
    "打开记忆管家.command": "agent",
    "管理自动记忆.command": "learning",
    "查看全局整理.command": "home",
    "打开图片库.command": "images",
    "查看待核图片.command": "images-review",
    "检查 HTTPS.command": "check-https",
}


# Reject unknown files even if accidentally staged with git add -f.
# Only reviewed README and Studio artwork may enter an archive. Do not allow arbitrary screenshots.
BRAND_ART = {
    "docs/recall.svg": "bb99a65d2e8add8ebe089ca2d3913ba1a2e70dc4f64948acfa83b6fb0a95769e",
    "docs/recall-dark.svg": "22cf190d018d0d5e466449960e8263d438eefdec9fbb5b4b4577624bd5cd3436",
    "docs/recall-studio.png": "9d437b129932d02d0b9f21c96b8e39b41aa8d4be71256e77b8c26c1eb1449186",
    "studio/day.png": "74da5e85b88c93c277bc7fac70032bf63d5d744dd199ace5802d775ecc89c17e",
    "studio/night.png": "f5d17c1456200479cf8d7a8576075f3414ca47b839b1f78aff7fda1c354afaaf",
}
SPECIAL = {
    *BRAND_ART,
    ".gitignore", ".dockerignore", ".env.example", "THIRD_PARTY_NOTICES.md", "Dockerfile", "compose.yaml", "requirements.lock",
    "Start Recall.command", "LICENSE", "LICENSE.md", "NOTICE", "NOTICE.md",
    "README.md", "README.en.md", "CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md",
    "tests/retrieval-acceptance.md", "adapters/recall/plugin.yaml", "mac/build-chatgpt-login", "mac/build-draft-receipts",
    "mac/build-images", "mac/check-https", "mac/install-studio-key",
    "mac/recall", "mac/recall-key", "mac/recall-key-save", "mac/service",
}
EXTENSIONS = {
    ".": {".py"}, "adapters": {".py"}, "adapters/recall": {".py"},
    "mac": {".py", ".swift"}, "studio": {".html", ".css", ".js"},
    "examples": {".mjs"}, "tests": {".py", ".mjs", ".cjs"},
    "docs": {".md"}, "scripts": {".py", ".sh"},
}
REQUIRED = {
    *BRAND_ART, "README.en.md",
    "LICENSE", "THIRD_PARTY_NOTICES.md", "scripts/docker.sh",
    "README.md", "recall.py", "deploy_config.py", "runtime_config.py", "requirements.lock",
    "Dockerfile", "compose.yaml", ".dockerignore", "Start Recall.command",
    "scripts/launch.py", "scripts/prepare_model.py", "scripts/studio.py", "scripts/mac.sh",
    "mac/install_private.py", "mac/build_private_kit.py", "mac/StudioLogin.swift",
    "mac/ChatGPTLogin.swift", "mac/Vision.swift", "mac/check-https", "mac/install-studio-key",
    "adapters/recall/client.py", "tests/integration.py", "studio/index.html",
    "docs/architecture.md", "docs/quickstart.md",
}
SECRET = re.compile(
    rb"rka_[a-zA-Z0-9_-]{44}|rke_[0-9a-f]{64}|sk-[a-zA-Z0-9_-]{30,}|"
    rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----\s+[a-zA-Z0-9+/=]{24,}"
)


def source_path(name):
    path = Path(name)
    if (name not in SPECIAL and
            (not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", path.name)
             or path.suffix not in EXTENSIONS.get(str(path.parent), set()))):
        raise ValueError(f"请核实未在打包清单内的文件 {name}")


def source_content(name, data):
    if name in BRAND_ART:
        if hashlib.sha256(data).hexdigest() != BRAND_ART[name]:
            raise ValueError(f"品牌配图已变更，请核对内容及摘要 {name}")
        return
    if b"\x00" in data or SECRET.search(data) or (name in REQUIRED and not data):
        raise ValueError(f"请核实文件内容 {name}")
    data.decode("utf-8")


def check_source(root):
    """Validate a freshly extracted source tree without loading its modules or invoking Git."""
    paths = set()
    for parent, dirs, files in os.walk(root):
        folder = Path(parent)
        if folder == root and ".git" in dirs:
            dirs.remove(".git")
        for name in dirs:
            path = folder / name
            if path.is_symlink() or str(path.relative_to(root)) not in EXTENSIONS:
                raise ValueError(f"发现未知目录或链接 {path.relative_to(root)}")
        for name in files:
            path = folder / name
            relative = str(path.relative_to(root))
            if relative == ".git" or name == ".DS_Store":
                continue
            source_path(relative)
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"发现链接或特殊文件 {relative}")
            source_content(relative, path.read_bytes())
            paths.add(relative)
    if REQUIRED - paths:
        raise ValueError("缺少必要源码 " + ", ".join(sorted(REQUIRED - paths)))
    return len(paths)


def tracked(revision):
    data = subprocess.check_output(["git", "ls-tree", "-rz", revision], cwd=ROOT)
    paths = set()
    for record in data.rstrip(b"\0").split(b"\0"):
        mode, name = record.decode().split("\t", 1)
        if mode.split()[0] not in ("100644", "100755"):
            raise ValueError("源码包禁止符号链接和子模块")
        source_path(name)
        paths.add(name)
    if REQUIRED - paths:
        raise ValueError("缺少必要源码 " + ", ".join(sorted(REQUIRED - paths)))
    return paths


def shortcut(mode, version):
    if mode == "check-https":
        return (ROOT / "mac/check-https").read_text().replace("${0:A:h:h}", "${0:A:h}")
    preamble = """#!/bin/zsh
set -eu
umask 077
export PATH="/usr/bin:/bin:/usr/sbin:/sbin"
here="${0:A:h}"
"""
    web = {"home": "#home", "learning": "#learning", "images": "#images", "agent": "#desk", "studio-web": ""}
    if mode in web or mode in {"first-password", "show-code"}:
        preamble += 'base=$(/usr/bin/python3 -IBS "$here/deploy_config.py" origin)\n'
        if mode in web:
            return preamble + f'exec /usr/bin/open "$base/{web[mode]}"\n'
        flag = "--code" if mode == "show-code" else "--open"
        return preamble + f"""helper="$HOME/Library/Application Support/Recall Beta Bridge/StudioSetup-beta1"
if [[ ! -x "$helper" || -L "$helper" || ! -O "$helper" ]]; then
  print -u2 "请使用已配对的 Mac 打开首次设置工具。"
  exit 1
fi
exec "$helper" {flag}
"""
    return preamble + f"""unset PYTHONPATH PYTHONHOME RECALL_HOME RECALL_PORT RECALL_MODEL
/usr/bin/python3 -IBS "$here/deploy_config.py" host >/dev/null
cd "${{RECALL_CLIENT_DIR:-$here/Recall}}" || exit 1
action={mode}
if [[ "$action" == "copy-api-key" ]]; then
  exec .runtime/bin/python -EsB http_key.py copy
fi
if [[ "$action" == "open" && "${{1:-}}" == "--check" ]]; then action=check; fi
.runtime/bin/python -EsB preview.py "$action" --release {version} || {{
  if [[ -t 0 ]]; then read -r "?按回车关闭  "; fi
  exit 1
}}
"""


def package(directory):
    if not (ROOT / ".git").exists():
        raise RuntimeError("重新打包需要完整 Git 仓库。解压版可用 python3 -B package_release.py --check 进行源码检查。")
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
        raise RuntimeError("请先确认当前提交和未保存的改动")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    build = subprocess.check_output(["git", "rev-parse", "--short", revision], cwd=ROOT, text=True).strip()
    paths = tracked(revision)
    directory.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if directory.exists() or directory.is_symlink():
        raise FileExistsError(directory)
    with tempfile.TemporaryDirectory(dir=directory.parent) as temp:
        stage = Path(temp)
        archive = stage / f"EternityX-{VERSION}-source.zip"
        subprocess.run(["git", "archive", "--format=zip", "--prefix=Recall/", "-o", str(archive), revision],
                       cwd=ROOT, check=True)
        with zipfile.ZipFile(archive) as bundle:
            files = {item.filename for item in bundle.infolist() if not item.is_dir()}
            if files != {"Recall/" + name for name in paths} or bundle.testzip():
                raise ValueError("源码包内容与已审核提交不符")
            (stage / "docs").mkdir(mode=0o700)
            for name in sorted(paths):
                data = bundle.read("Recall/" + name)
                source_content(name, data)
                if name.startswith("docs/") or name == "deploy_config.py":
                    (stage / name).write_bytes(data)
                elif name == "README.md":
                    (stage / "使用说明.md").write_bytes(data)
        for name, action in SHORTCUTS.items():
            job = stage / name
            job.write_text(shortcut(action, build))
            job.chmod(0o700)
            if Path("/bin/zsh").is_file():
                subprocess.run(["/bin/zsh", "-n", str(job)], check=True)
        with archive.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        (stage / "SHA256SUMS").write_text(digest + "  " + archive.name + "\n")
        size = archive.stat().st_size
        stage.rename(directory)
    print(DISPLAY, VERSION, build, "source checked", size, "bytes")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path, nargs="?", help="新的发布目录，要求干净的 Git 工作树")
    parser.add_argument("--check", action="store_true", help="检查刚解压的源码目录，不需要 Git")
    args = parser.parse_args()
    if args.check == bool(args.directory):
        parser.error("请指定 --check 或发布目录，二选一")
    try:
        if args.check:
            print(DISPLAY, VERSION, "源码结构与常见凭据格式检查通过，文件数", check_source(ROOT))
        else:
            package(args.directory.absolute())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"EternityX · {error}\n")
