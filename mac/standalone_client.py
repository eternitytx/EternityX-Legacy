"""Detach an existing, trusted macOS Recall installation from a build or server tree."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import codex_setup as setup
from codex_setup import need


def runtime(dest, adapter):
    base = Path(sys.base_prefix)
    lib = Path("lib") / ("python%d.%d" % sys.version_info[:2])
    packages = lib / "site-packages"
    need(sys.prefix != sys.base_prefix and base.is_relative_to(Path.home())
         and (base / "lib/libpython3.11.dylib").is_file()
         and sys.version_info[:2] == (3, 11), "请使用 Recall 独立 Python 3.11 的虚拟环境。")
    python = dest / "python"
    (python / "bin").mkdir(parents=True)
    shutil.copy2(base / "bin/python3.11", python / "bin/python3.11")
    (python / "lib").mkdir()
    shutil.copy2(base / "lib/libpython3.11.dylib", python / "lib/libpython3.11.dylib")
    skip = ("__pycache__", "*.pyc", "*.pth")
    shutil.copytree(base / lib, python / lib, symlinks=True,
                    ignore=shutil.ignore_patterns(*skip, "site-packages"))
    shutil.copytree(Path(sys.prefix) / packages, python / packages, symlinks=True,
                    ignore=shutil.ignore_patterns(*skip, "llama_cpp*", "numpy*", "diskcache*", "fastapi*"))
    for directory in [Path("."), Path("recall")]:
        folder = dest / "adapters" / directory
        folder.mkdir(parents=True, exist_ok=True)
        for item in (adapter / directory).glob("*.py"):
            need(not item.is_symlink(), "适配器目录包含未确认的链接。")
            shutil.copy2(item, folder)
    for item in dest.rglob("*"):
        if item.is_symlink():
            need(item.resolve().is_relative_to(dest), "客户端仍引用外部文件。")
    exe = python / "bin/python3.11"
    subprocess.run([exe, "-I", "-B", "-c",
                    "import sys, ssl, mcp; assert sys.prefix == sys.argv[1]", python], check=True)
    return str(exe)


def launcher(url, folder):
    parsed = urlsplit(url)
    need(parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password
         and parsed.path in ("", "/") and not parsed.query and not parsed.fragment,
         "请提供不含凭据的 Studio HTTPS 根地址。")
    contents = folder / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    info = dict(CFBundleName="Recall", CFBundleExecutable="Recall", CFBundlePackageType="APPL",
                CFBundleIdentifier="app.recall.studio-launcher", CFBundleVersion="1",
                LSUIElement=True, RecallStudioURL=url)
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    program = b"""
#import <AppKit/AppKit.h>
int main(void) {
    @autoreleasepool {
        NSString *s = [NSBundle.mainBundle objectForInfoDictionaryKey:@"RecallStudioURL"];
        NSURL *u = [NSURL URLWithString:s];
        return [u.scheme isEqual:@"https"] && [NSWorkspace.sharedWorkspace openURL:u] ? 0 : 1;
    }
}
"""
    subprocess.run(["xcrun", "clang", "-fno-modules", "-framework", "AppKit", "-x", "objective-c",
                    "-", "-o", contents / "MacOS/Recall"], input=program, check=True)
    subprocess.run(["codesign", "--force", "--sign", "-", folder], check=True)
    subprocess.run(["codesign", "--verify", "--strict", folder], check=True)


def migrate(url, hooks):
    home = Path.home() / ".codex"
    tx = setup.Changes(home)
    config = home / "config.toml"
    raw = tx.get(config)
    settings = tomllib.loads(raw)
    server = settings["mcp_servers"]["recall"]
    old, args = server["command"], server["args"]
    need(old == sys.executable and len(args) == 3 and args[1] == "--config"
         and Path(args[0]).name == "mcp_stdio.py" and Path(args[0]).is_absolute()
         and Path(args[2]).is_absolute() and Path(args[2]).is_file(), "当前 MCP 启动方式不匹配。")
    need(hooks.parent == home and hooks.resolve() == hooks, "请指定现有的独立钩子目录。")
    previous = setup.hook_command(hooks, old)
    check = setup.Changes(home, check=True)
    expected = setup.update_hooks(check, previous, True)
    root = Path.home()
    setup.verify_host(home, root, previous, expected, trusted=True)
    need(tx.get(home / "hooks.json") == check.before[home / "hooks.json"], "钩子已被修改。")
    releases = root / "Library/Application Support/RecallClient/releases"
    releases.mkdir(mode=0o700, parents=True, exist_ok=True)
    setup.private(releases.parent)
    setup.private(releases)
    dest = Path(tempfile.mkdtemp(prefix="client-", dir=releases))
    app = root / "Applications/Recall.app"
    try:
        exe = runtime(dest, Path(args[0]).parent)
        if url:
            need(not os.path.lexists(app), "Recall.app 已存在，请保留原应用并省略 --studio。")
            launcher(url, dest / "Recall.app")
        server.update(command=exe, args=["-I", "-B", str(dest / "adapters/mcp_stdio.py"), *args[1:]])
        pattern = r'(?ms)^\[mcp_servers\.recall\][ \t]*\n.*?(?=^\[|\Z)'
        def replace(match):
            section = match.group()
            for key in ("command", "args"):
                value = json.dumps(server[key], ensure_ascii=False)
                section, n = re.subn(r"(?m)^" + key + r"[ \t]*=[^\n]*$",
                                     lambda _: key + " = " + value, section)
                need(n == 1, "仅支持标准 MCP 配置。")
            return section
        updated = re.sub(pattern, replace, raw)
        need(tomllib.loads(updated) == settings, "配置差异超出本次安装范围。")
        tx.put(config, updated, secret=True)
        command = setup.hook_command(hooks, exe)
        expected = setup.update_hooks(tx, command, True, previous=(previous,))
        rows = setup.verify_host(home, root, command, expected, trusted=False)
        setup.approve_reviewed(tx, rows, expected)
        def verify(call):
            need("access" in call("recall_capabilities"), "Recall 身份验证失败。")
        setup.verify_host(home, root, command, expected, trusted=True, verify_mcp=verify)
        if url:
            app.parent.mkdir(exist_ok=True)
            (dest / "Recall.app").rename(app)
    except BaseException:
        tx.rollback()
        shutil.rmtree(dest)
        raise
    print("MCP 和三个原有钩子已验证。", dest, "配置备份", tx.folder)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--studio", help="Optional Studio HTTPS origin for a browser launcher")
    parser.add_argument("--hooks", type=Path, required=True, help="Existing trusted Recall hooks directory")
    options = parser.parse_args()
    migrate(options.studio, options.hooks)
