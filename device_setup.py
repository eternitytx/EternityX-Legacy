"""Install a private device kit. Only the stdio launch configuration goes to stdout."""
import argparse
import contextlib
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
import warnings

from mac import codex_setup as setup


BASE = Path(__file__).resolve().parent
KEY = re.compile(r"rka_[A-Za-z0-9_-]{44}")


def require(ok):
    if not ok:
        raise ValueError("设备安装配置无效或与现有身份冲突。")


def read_key(prompt="EternityX 设备密钥："):
    if sys.stdin.isatty():
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            return getpass.getpass(prompt).strip()
    return sys.stdin.readline(256).strip()


def copy_code(tx, source, target):
    tx.mkdir(target)
    for path in sorted(source.rglob("*")):
        if path.suffix != ".py" and path.name != "plugin.yaml":
            continue
        require(not path.is_symlink() and path.resolve().is_relative_to(source))
        dest = target / path.relative_to(source)
        tx.mkdir(dest.parent)
        tx.put(dest, path.read_text(encoding="utf-8"))


def codex(tx, host, root, profile, requested):
    from adapters.codex_hook import workspace

    access = root / "access.json"
    prior = json.loads(tx.get(access) or "{}")
    paths = requested or prior.get("cwds") or [str(Path.home() / "Documents/Recall Projects")]
    roots = []
    for value in paths:
        path = Path(value).expanduser()
        if not requested and not prior and not path.exists():
            tx.mkdir(path)
        require(path.is_absolute() and not path.is_symlink())
        work = workspace(path)
        require(not work.is_relative_to(host.home) and not root.is_relative_to(work))
        roots.append(str(work))
    profile.update(cwds=list(dict.fromkeys(roots)), learning_identity="codex_desktop",
                   codex_home=str(host.home))
    tx.put(access, setup.dump(profile), secret=True)
    setup.update_hooks(host, setup.hook_command(root), profile["learning"])


def install(args, key):
    from adapters.device_mcp import connect

    url = args.url.rstrip("/")
    parsed = urlsplit(url)
    require(parsed.hostname and parsed.username is None and parsed.password is None
            and not parsed.query and not parsed.fragment and url.isprintable()
            and (parsed.scheme == "https" or
                 (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1"))))
    require(KEY.fullmatch(key) and args.program.strip() and args.channel in ("codex", "hermes", "mcp"))
    require(all(len(v) <= 60 and v.isprintable() for v in (args.program, args.agent)))
    require(not args.cwd or args.channel == "codex")
    remote = getattr(args, "remote", False)
    if remote:
        from mac import remote_mcp
        require(sys.version_info >= (3, 11) and args.channel in ("codex", "hermes"))
        require(args.channel != "codex" or args.cwd)
    pairing = getattr(args, "pair", False)
    if pairing:
        require(remote and key.startswith("rka_once_"))
        if args.channel == "codex":
            import tomllib
            directory = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
            require(directory.is_absolute() and not directory.is_symlink())
            current = tomllib.loads(setup.read(directory / "config.toml") or "")
            require("recall" not in current.get("mcp_servers", {}))
            hooks = setup.read(directory / "hooks.json") or ""
            require("codex_hook.py" not in hooks)
    config = dict(url=url, key=key, channel=args.channel, program=args.program, agent=args.agent)
    if pairing:
        registration = connect(config, pairing=True)
    else:
        with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            registration = connect(config)
    require(re.fullmatch("[0-9a-f]{32}", registration["client"]))
    # Rotation keeps the server client ID, so paths, hook trust and the MCP entry survive.
    slot = hashlib.sha256(setup.dump([url, args.channel, registration["client"]]).encode()).hexdigest()[:24]
    home = Path.home().resolve()
    base = home / ".recall"
    setup.private(base, create=True)
    tx = setup.Changes(base)
    root = base / "devices" / slot
    device = root / "device.json"
    host = None
    try:
        tx.mkdir(root.parent)
        tx.mkdir(root)
        old = tx.get(device)
        if old is not None:
            previous = json.loads(old)
            require(previous["url"] == url and previous["channel"] == args.channel
                    and previous["program"].casefold() == args.program.casefold())
        if pairing:
            require(old is None)
        else:
            tx.put(device, setup.dump(config), secret=True)
        token = registration["token"]
        proof = registration["learning_proof"]
        require(KEY.fullmatch(token) and token != key and registration["channel"] == args.channel
                and (proof == "" if args.channel == "mcp" else re.fullmatch("[0-9a-f]{64}", proof)))
        identity = {k: registration[k] for k in ("client", "user", "project")}
        binding = root / "identity.json"
        saved = tx.get(binding)
        require(all(identity.values()) and (saved is None or json.loads(saved) == identity))
        tx.put(binding, setup.dump(identity))
        copy_code(tx, BASE / "adapters", root / "adapters")
        script = root / "adapters/device_mcp.py"
        require(script.is_file())
        profile = dict(url=url, token=token, capture="off", allow_consult=True, learning=bool(proof))
        if proof:
            profile["learning_proof"] = proof
        if remote:
            remote_mcp.verify(profile)
        if (BASE / "file_guard.py").is_file():
            tx.put(root / "file_guard.py", (BASE / "file_guard.py").read_text())
        if args.channel == "codex":
            directory = Path(os.environ.get("CODEX_HOME") or home / ".codex")
            require(directory.is_absolute() and not directory.is_symlink())
            if not directory.exists():
                directory.mkdir(mode=0o700)
            info = directory.stat()
            require(directory.is_dir() and info.st_uid == os.getuid() and not info.st_mode & 0o022)
            host = setup.Changes(directory.resolve())
            codex(tx, host, root, profile, args.cwd)
            if remote:
                remote_mcp.codex(host, root / "access.json", url)
        elif args.channel == "hermes":
            profile["learning_identity"] = "hermes_local"
            hermes = root / "hermes"
            tx.mkdir(hermes)
            tx.mkdir(hermes / "plugins")
            copy_code(tx, BASE / "adapters/recall", hermes / "plugins/recall")
            require((hermes / "plugins/recall/plugin.yaml").is_file())
            if (root / "file_guard.py").is_file():
                tx.put(hermes / "plugins/recall/file_guard.py", (root / "file_guard.py").read_text())
            old = json.loads(tx.get(hermes / "recall.json") or "{}")
            tx.put(hermes / "recall.json", setup.dump(profile), secret=True)
            settings = hermes / "config.yaml"
            if remote:
                remote_mcp.hermes(tx, hermes, profile, old)
            elif tx.get(settings) is None:
                tx.put(settings, "memory:\n  provider: recall\n")
        if remote:
            return dict(transport="streamable_http", channel=args.channel, verified=True,
                        home=str(host.home if host else hermes), trust_required=args.channel == "codex")
        command = dict(command=sys.executable, args=["-I", "-B", str(script), "--config", str(device)])
        return {"mcpServers": {"recall_" + slot: command}}
    except BaseException:
        try:
            if host:
                host.rollback()
        finally:
            tx.rollback()
        raise


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--url", required=True)
    parser.add_argument("--channel", required=True, choices=("codex", "hermes", "mcp"))
    parser.add_argument("--program", required=True)
    parser.add_argument("--remote", action="store_true", help="配置远程 MCP 与本地自动记忆组件")
    parser.add_argument("--pair", action="store_true", help="从标准输入读取 10 分钟一次性授权码")
    parser.add_argument("--agent", default="")
    parser.add_argument("--cwd", action="append", help="Codex 工作目录，可重复指定")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        value = read_key("一次性授权码：") if args.pair else read_key()
        launch = install(args, value)
    except (Exception, KeyboardInterrupt, SystemExit):
        print("EternityX 安装未完成，请核对连接、身份、目录权限和已有配置。", file=sys.stderr)
        return 1
    if args.channel == "hermes" and not args.remote:
        print("Hermes 请将 HERMES_HOME 指向 device.json 同目录下的 hermes 子目录。", file=sys.stderr)
    if args.channel == "codex":
        print("请在 Codex 中检查并信任新安装的 Recall 钩子。", file=sys.stderr)
    print(json.dumps(launch, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
