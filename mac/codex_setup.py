"""Shared macOS hook installer. No credentials, shell commands or transcripts in diagnostics."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile

EVENTS = {
    "UserPromptSubmit": ("userPromptSubmit", "user_prompt_submit", 6),
    "Stop": ("stop", "stop", 4),
    "SessionEnd": ("sessionEnd", "session_end", 1),
}
FILES = (
    "adapters/__init__.py", "adapters/codex_hook.py", "adapters/recall/__init__.py",
    "adapters/recall/client.py", "adapters/recall/delivery.py", "adapters/recall/learning.py",
    "adapters/recall/turn_consent.py", "adapters/recall/evidence.py", "adapters/recall/activity.py",
    "adapters/recall/checkout.py",
)


class SetupError(RuntimeError):
    """Messages in this class are safe to show in a native prompt."""


def need(condition, message):
    if not condition:
        raise SetupError(message)


def dump(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def read(path):
    need(not path.is_symlink(), "发现配置文件链接，已保留原文件。")
    if not path.exists():
        return None
    info = path.stat()
    need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid(),
         "存在不属于本人的文件或多重链接。")
    return path.read_bytes().decode("utf-8")


def atomic(path, text, mode=0o600):
    temp = tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, delete=False)
    try:
        with temp:
            os.fchmod(temp.fileno(), mode)
            temp.write(text.encode("utf-8"))
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    except BaseException:
        Path(temp.name).unlink(missing_ok=True)
        raise


def private(path, create=False):
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
         "需要本人专用的私有目录。")


class Changes:
    """Compare on write and rollback. Preserve concurrent edits, even after validation failed."""
    def __init__(self, home, check=False):
        self.home = home
        self.check = check
        self.before = {}
        self.after = {}
        self.modes = {}
        self.folder = None
        self.created = []

    def mkdir(self, path):
        if not path.exists():
            need(not self.check, "安装目录不完整。")
            if not path.parent.exists():
                self.mkdir(path.parent)
            private(path, create=True)
            self.created.append(path)
        private(path)

    def get(self, path):
        if path not in self.before:
            self.before[path] = read(path)
            self.modes[path] = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
        return self.after.get(path, self.before[path])

    def manifest(self, pending):
        if not self.folder:
            return
        rows = [dict(path=str(p.relative_to(self.home)), mode=self.modes[p],
                     original=None if self.before[p] is None else str(list(self.before).index(p)),
                     before=digest(self.before[p]) if self.before[p] is not None else None,
                     after=digest(v)) for p, v in pending.items()]
        atomic(self.folder / "manifest.json", dump(rows))

    def put(self, path, text, *, secret=False):
        old = self.get(path)
        need(path.resolve().is_relative_to(self.home) and not path.is_symlink(), "安装范围不符。")
        need(not self.modes[path] & 0o022, "请先确认配置仅本人可写。")
        if secret and path not in self.after and self.modes[path] & 0o077:
            # A fresh macOS config can be world-readable before it contains
            # a credential. Restrict the replacement from its first byte.
            need(old != text and path.name == "config.toml" and "Bearer " not in (old or ""),
                 "旧凭据可被其他用户读取，请先核对权限。")
        need(read(path) == old, "文件被其他程序更新，已停止本次改动。")
        if old == text:
            return
        need(not self.check, "安装内容与当前版本不一致。")
        if self.folder is None:
            base = self.home / "recall-backups"
            private(base, create=True)
            self.folder = Path(tempfile.mkdtemp(prefix="before-v3-", dir=base))
        if path not in self.after and old is not None:
            backup = self.folder / str(list(self.before).index(path))
            atomic(backup, old)
            need(backup.read_bytes() == old.encode(), "备份读回失败。")
        # Journal the intended change first. If the trust write fails, the
        # previous MCP write is still the last version we actually installed.
        self.manifest({**self.after, path: text})
        atomic(path, text, 0o600 if secret else self.modes[path])
        self.after[path] = text
        need(read(path) == text, "文件落盘核对失败。")

    def rollback(self):
        missed = 0
        for p, expected in reversed(list(self.after.items())):
            try:
                old, current = self.before[p], read(p)
                if current == old:
                    continue
                if current != expected:
                    missed += 1
                elif old is None:
                    p.unlink()
                else:
                    atomic(p, old, self.modes[p])
                    need(read(p) == old, "原文件读回失败。")
            except (OSError, SetupError):
                missed += 1
        for folder in reversed(self.created):
            try:
                folder.rmdir()
            except OSError:
                pass
        need(not missed, "发现并发修改，已保留新内容和对应备份，请核对回滚记录。")


def executable():
    paths = [Path(f"/Applications/{app}.app/Contents/Resources/{tail}")
             for app in ("ChatGPT", "Codex")
             for tail in ("codex-cli/CodexCLI.app/Contents/MacOS/codex", "codex")]
    paths += [Path.home() / ".local/bin/codex"]
    if shutil.which("codex"):
        paths.append(Path(shutil.which("codex")))
    item = next((str(p) for p in paths if p.is_file() and os.access(p, os.X_OK)), None)
    need(item, "未找到可运行的 Codex，请先安装并打开 Codex。")
    return item


def hook_command(directory, python=None):
    return shlex.join([python or sys.executable, "-I", "-B", "-S",
                       str(directory / "adapters/codex_hook.py"), str(directory / "access.json")])


def update_hooks(tx, command, learning, previous=()):
    """Replace only an exact prior installation. Leave all unrelated groups and rules in place."""
    path = tx.home / "hooks.json"
    raw = tx.get(path)
    data = json.loads(raw or "{}")
    hooks = data.setdefault("hooks", {})
    expected = {}
    for name, (event, key, seconds) in EVENTS.items():
        groups = hooks.get(name, [])
        positions = []
        for i, group in enumerate(groups):
            for j, hook in enumerate(group["hooks"]):
                cmd = hook.get("command", "")
                if "recall" not in cmd.lower():
                    continue
                need(cmd == command or cmd in previous, "已有其他 Recall 钩子，原配置未覆盖。")
                need(set(group) == {"hooks"} and set(hook) <= {"type", "command", "timeout", "async"}
                     and hook.get("type") == "command"
                     and not hook.get("async"), "已有自定义钩子规则，请单独核对。")
                positions.append((i, j))
        need(len(positions) <= 1, "同一事件存在多个 Recall 钩子。")
        if not learning and name != "UserPromptSubmit":
            if positions:
                i, j = positions[0]
                need(len(groups[i]["hooks"]) == 1 and i == len(groups) - 1,
                     "停用会改变其他钩子的编号，请先分离自定义钩子。")
                groups.pop()
                if not groups:
                    del hooks[name]
            continue
        entry = dict(type="command", command=command, timeout=seconds)
        if positions:
            i, j = positions[0]
            groups[i]["hooks"][j] = entry
        else:
            i, j = len(groups), 0
            groups.append(dict(hooks=[entry]))
            hooks[name] = groups
        expected[event] = f"{path}:{key}:{i}:{j}"
    if not raw or json.loads(raw) != data:
        tx.put(path, dump(data))
    return expected


def _timeout(*_):
    raise SetupError("Codex 验证超时，未完成的本机改动将回滚。")


def verify_host(home, root, command, expected, *, trusted, verify_mcp=None, exe=None):
    """Use a real fresh app-server process. Never run a turn, a transcript scan or a trust bypass."""
    worker = subprocess.Popen([exe or executable(), "app-server"], cwd=root,
                              env=dict(os.environ, CODEX_HOME=str(home)),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True)
    counter = 0

    def send(**message):
        worker.stdin.write(json.dumps(dict(jsonrpc="2.0", **message)) + "\n")
        worker.stdin.flush()

    def ask(method, **params):
        nonlocal counter
        counter += 1
        send(id=counter, method=method, params=params)
        for line in worker.stdout:
            packet = json.loads(line)
            if packet.get("id") == counter:
                need("result" in packet, "Codex 无法完成 " + method + "，请核对版本和配置。")
                return packet["result"]
        raise SetupError("Codex 进程提前退出。")

    try:
        prior = signal.signal(signal.SIGALRM, _timeout)
        signal.alarm(55)
        ask("initialize", clientInfo=dict(name="recall_setup", version="0.99.0-beta.1"),
            capabilities=dict(experimentalApi=True))
        send(method="initialized")
        thread = ask("thread/start", cwd=str(root), ephemeral=True, approvalPolicy="never",
                     sandbox="read-only")["thread"]["id"] if trusted else None
        reply = ask("hooks/list", **({"threadId": thread} if thread else {"cwds": [str(root)]}))
        data = reply["data"][0]
        need(not data.get("errors"), "Codex 钩子配置存在错误。")
        rows = [r for r in data["hooks"] if r.get("command") == command]
        need(len(rows) == len(expected) and {i["eventName"] for i in rows} == set(expected),
             "Codex 未发现预期的独立钩子，请确认版本支持 Stop 和 SessionEnd。")
        for item in rows:
            need(item["key"] == expected[item["eventName"]] and item.get("enabled")
                 and not item.get("isManaged") and Path(item["sourcePath"]).resolve() == home / "hooks.json"
                 and re.fullmatch(r"sha256:[0-9a-f]{64}", item.get("currentHash", "")),
                 "安装路径、钩子来源或摘要不符，未信任。")
            if trusted:
                need(item["trustStatus"] == "trusted", "新进程尚未认可本次钩子，请检查信任设置。")
        if trusted and verify_mcp:
            def call(tool, **args):
                result = ask("mcpServer/tool/call", threadId=thread, server="recall", tool=tool, arguments=args)
                need(not result.get("isError"), "MCP 工具调用失败。")
                return json.loads(result["content"][0]["text"])
            verify_mcp(call)
        return rows
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, prior)
        worker.terminate()
        try:
            worker.wait(timeout=3)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait()
        worker.stdin.close()
        worker.stdout.close()


def approve_reviewed(tx, rows, expected):
    """Record only the hashes verified against the explicitly selected commands."""
    path = tx.home / "config.toml"
    text = tx.get(path) or ""
    for item in rows:
        key, value = item["key"], item["currentHash"]
        need(expected.get(item["eventName"]) == key and re.fullmatch(r"sha256:[0-9a-f]{64}", value),
             "未预期的钩子标识。")
        if item["trustStatus"] == "trusted":
            continue
        section = "[hooks.state." + json.dumps(key, ensure_ascii=False) + "]"
        assignment = "trusted_hash = " + json.dumps(value)
        old = re.compile(r"(?m)^" + re.escape(section) + r"[ \t]*\r?\n"
                         r'[ \t]*trusted_hash\s*=\s*"sha256:[0-9a-f]{64}"[ \t]*$')
        if old.search(text):
            text, total = old.subn(lambda m: section + "\n" + assignment, text)
            need(total == 1, "发现重复信任项。")
        else:
            need(key not in text, "旧信任项为自定义格式，未覆盖。")
            text += "\n" + section + "\n" + assignment + "\n"
    tx.put(path, text, secret=True)


def install_code(tx, origin, destination):
    tx.mkdir(destination)
    for name in FILES:
        target = destination / name
        tx.mkdir(target.parent)
        tx.put(target, (origin / name).read_text())


def probe(command, root, query, *, nonempty=True):
    def test(message, cwd):
        data = dump(dict(hook_event_name="UserPromptSubmit", prompt=message, cwd=str(cwd)))
        result = subprocess.check_output(shlex.split(command), input=data.encode(), timeout=8,
                                         cwd=root, stderr=subprocess.DEVNULL,
                                         env=dict(os.environ, CODEX_HOME=str(
                                             Path(shlex.split(command)[-1]).parent.parent)))
        return json.loads(result)
    found = test(query, root).get("hookSpecificOutput", {}).get("additionalContext")
    need(found or not nonempty, "未取得预期的召回结果，请核对网络与本人空间。")
    need(not test("这轮不要召回记忆", root) and not test(query, "/"), "召回范围核验失败。")
