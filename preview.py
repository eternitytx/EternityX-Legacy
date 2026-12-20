"""macOS launcher for a versioned SSH installation and its optional login check."""

import argparse
import contextlib
import fcntl
import hashlib
import ipaddress
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from deploy_config import ssh_host, remote_setup
import runtime_config

BASE = Path(__file__).resolve().parent
SUPPORT = Path.home() / "Library/Application Support"
BRIDGE = SUPPORT / "Recall Beta Bridge"
ROOT = runtime_config.root()
DATA = ROOT / "data"
RUN = ROOT / "run"
HOST = os.environ.get("RECALL_SSH_HOST", "")
DESTINATION = hashlib.sha256((HOST + "\0" + os.environ.get("RECALL_REMOTE_PROFILE", "")).encode()).hexdigest()[:12]
CONTROL = BRIDGE / f"{DESTINATION}.sock"
PID = RUN / "server.json"
# Use separate local and server ports for SSH forwarding.
FORWARD_PORT = 19741
SERVER_PORT = 19742
PORT = FORWARD_PORT
URL = f"http://127.0.0.1:{PORT}"
MODEL = "bge-small-zh-v1.5-f16.gguf"
CHECKSUM = "ab9b81d9cd329c712eee379cf0068eabe6a5e2a01d0def61535eba9384085e2c"
SSH = ["/usr/bin/ssh", "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]


@contextlib.contextmanager
def lock(root):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.is_symlink() or root.stat().st_uid != os.geteuid() or root.stat().st_mode & 0o077:
        raise RuntimeError("专用数据目录必须由当前账户持有，且仅本人可访问")
    with (root / "startup.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RuntimeError("服务意外重定向")


def request(path, data=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(
        URL + path, data=json.dumps(data).encode() if data is not None else None, headers=headers
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(req, timeout=3) as resp:
        return json.load(resp)


def listening():
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def owns(info):
    pid = info.get("pid")
    if type(pid) is not int or pid <= 1:
        return False
    result = subprocess.run(
        ["/usr/sbin/lsof", "-nP", "-a", "-p", str(pid), "-iTCP:" + str(PORT), "-sTCP:LISTEN", "-t"],
        capture_output=True,
        text=True,
    )
    return result.returncode == 0 and result.stdout.strip() == str(pid)


def verified(info):
    status = request("/health")
    if (
        not info.get("instance")
        or status.get("service") != "Recall"
        or status.get("instance") != info["instance"]
        or status.get("dimensions") != 512
    ):
        raise RuntimeError("连接的服务与当前实例不一致")
    return status


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def ensure_model():
    target = ROOT / "models" / MODEL
    if not target.is_file() or target.is_symlink() or digest(target) != CHECKSUM:
        raise RuntimeError("本地向量模型校验不符，未启动服务")


def assist_options(root):
    # Only an explicit, private, per-installation configuration may enable the helper.
    path = root / "assist.json"
    if not path.exists():
        return {}
    if (
        path.is_symlink()
        or not path.is_file()
        or path.stat().st_uid != os.geteuid()
        or path.stat().st_mode & 0o077
    ):
        raise RuntimeError("assist.json 必须归当前用户所有且仅本人可读写")
    data = json.loads(path.read_text())
    if (
        not isinstance(data, dict)
        or set(data) not in ({"url", "model"}, {"url", "model", "key_file"})
        or not all(isinstance(v, str) and v.strip() for v in data.values())
    ):
        raise RuntimeError("请在 assist.json 中填写 url、model 和可选的 key_file 加密引用")
    config = {"RECALL_ASSIST_URL": data["url"], "RECALL_ASSIST_MODEL": data["model"]}
    if (root / "assist.key").exists():
        raise RuntimeError("不自动读取旧的明文 assist.key，请改用 key_file 加密文件")
    if "key_file" in data:
        config["RECALL_ASSIST_KEY_FILE"] = data["key_file"]
    from assist import Assistant

    if not Assistant.config(config):
        raise RuntimeError("请填写明确的模型和服务地址")
    return config


def server_action(action):
    """Executed on the host via its existing user-level SSH account."""
    from local_keys import identity
    from vault import secure_dir

    secure_dir(ROOT)
    with lock(RUN):
        pause = RUN / "paused"
        if action == "ensure" and pause.exists():
            return {"paused": True}
        info = json.loads(PID.read_text()) if PID.is_file() else {}
        running = bool(info and owns(info))
        if running:
            verified(info)
        if action == "stop":
            pause.touch(mode=0o600)
            if running:
                os.kill(info["pid"], signal.SIGTERM)
                for _ in range(50):
                    if not owns(info):
                        break
                    time.sleep(0.1)
                else:
                    raise RuntimeError("服务暂未退出，请稍后再试")
            PID.unlink(missing_ok=True)
            return {"stopped": True}
        if running and info["release"] != BASE.name:
            raise RuntimeError("有其他版本的 Recall 正在运行，请先关闭旧版")
        user, project = identity(ROOT)
        secure_dir(DATA)
        if not (DATA / "recall.sqlite").is_file():
            raise RuntimeError("未找到已校验的数据库")
        if action in ("ticket", "images-ticket"):
            if not running:
                raise RuntimeError("服务尚未启动")
            from memory import Store
            from image_library import REVIEW

            return {
                "ticket": Store(DATA, None).issue(
                    user,
                    project,
                    REVIEW if action == "images-ticket" else "Studio",
                    "ticket",
                    True,
                    False,
                    120,
                    register=False,
                )
            }
        if running:
            if action == "start":
                pause.unlink(missing_ok=True)
            return info
        if listening():
            raise RuntimeError("服务器专用端口已被其他进程占用")
        ensure_model()
        env = {
            k: v
            for k, v in os.environ.items()
            if k in ("PATH", "HOME", "LANG", "USER", "TMPDIR", "SHELL",
                      "RECALL_FLASH_URL", "RECALL_FLASH_MODEL", "RECALL_ASTRA_URL", "RECALL_ASTRA_MODEL")
        }
        instance = secrets.token_hex(12)
        env.update(assist_options(ROOT / "config"))
        config = ROOT / "config/http.json"
        if config.exists():
            env["RECALL_HTTP_CONFIG"] = str(config)
        env.update(
            RECALL_PROFILE=str(runtime_config.profile()),
            RECALL_HOME=str(DATA),
            RECALL_PORT=str(PORT),
            RECALL_FORWARD_PORT=str(FORWARD_PORT),
            RECALL_INSTANCE=instance,
            RECALL_MODEL=str(ROOT / "models" / MODEL),
            RECALL_FILE_GUARD=str(runtime_config.profile() / ".recall-keys" / "reject"),
        )
        with (RUN / "recall.log").open("ab") as log:
            proc = subprocess.Popen(
                [sys.executable, "-B", str(BASE / "recall.py"), "serve"],
                env=env,
                cwd=BASE,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                close_fds=True,
                start_new_session=True,
            )
        info = {
            "instance": instance,
            "pid": proc.pid,
            "release": BASE.name,
            "project": project,
            "user": user,
        }
        for _ in range(160):
            if proc.poll() is not None:
                break
            if listening() and owns(info):
                try:
                    verified(info)
                    tmp = PID.with_suffix(".tmp")
                    tmp.write_text(json.dumps(info))
                    tmp.replace(PID)
                    if action == "start":
                        pause.unlink(missing_ok=True)
                    return info
                except OSError:
                    pass
            time.sleep(0.1)
        if proc.poll() is None:
            proc.terminate()
        raise RuntimeError("远程服务未能就绪，请检查配置目录下的 Recall/run/recall.log")


def _pinned_address(diagnostic):
    """Only a local resolver failure can precede a second connection attempt."""
    failed = re.fullmatch(
        r"ssh: Could not resolve hostname ([a-z0-9_.-]+\.local\.?): "
        r"(?:nodename nor servname provided, or not known|Name or service not known|"
        r"Temporary failure in name resolution)\r?\n?", diagnostic, re.I | re.ASCII
    )
    if not failed:
        return None
    config = subprocess.run(SSH + ["-G", HOST], capture_output=True, text=True, timeout=8)
    if config.returncode:
        return None
    fields = {}
    for line in config.stdout.splitlines():
        key, _, value = line.partition(" ")
        if key in ("hostname", "hostkeyalias"):
            if key in fields:
                return None
            fields[key] = value.strip()
    if fields.get("hostname", "").lower() != failed[1].lower():
        return None
    try:
        address = ipaddress.IPv4Address(fields.get("hostkeyalias", ""))
    except ValueError:
        return None
    # is_private also includes loopback, link-local and documentation addresses.
    if any(address in ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        return str(address)
    return None


def _connect(options, command=None):
    ssh_host(HOST)

    def attempt(extra):
        args = SSH + options + extra + [HOST]
        if command is not None:
            return subprocess.run(args + [command], capture_output=True, text=True, timeout=40)
        return subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=12)

    # OpenSSH -E isolates local diagnostics from remote stderr. A program
    # exiting 255 after doing work must never trigger a second invocation.
    with tempfile.NamedTemporaryFile() as log:
        result = attempt(["-E", log.name])
        if result.returncode != 255 or result.stdout or result.stderr:
            return result
        address = _pinned_address(log.read(4096).decode(errors="replace"))
    if not address:
        return result
    return attempt(["-o", "Hostname=" + address, "-o", "StrictHostKeyChecking=yes",
                    "-o", "UpdateHostKeys=no"])


def remote(release, action):
    if action not in ("ticket", "images-ticket", "start", "stop") or not re.fullmatch(
        r"[0-9a-f]{7,40}", release
    ):
        raise ValueError("无效的启动参数")
    cmd = remote_setup() + f"cd releases/{release} && .runtime/bin/python -EsB preview.py {action} --server"
    result = _connect(["-S", "none"], cmd)
    if result.returncode:
        if "Recall · " in result.stderr:
            raise RuntimeError(result.stderr.split("Recall · ")[-1].strip().splitlines()[0])
        raise RuntimeError("未连接到服务器上的对应版本，请检查局域网、SSH 和已安装版本")
    return json.loads(result.stdout)


def tunnel(action):
    ssh_host(HOST)
    control = ["-S", str(CONTROL)]
    check = SSH + control
    present = (
        subprocess.run(check + ["-O", "check", HOST], capture_output=True, timeout=10).returncode == 0
    )
    if action == "stop":
        if present:
            subprocess.run(check + ["-O", "exit", HOST], check=True, capture_output=True, timeout=10)
        return
    if not present:
        if listening():
            raise RuntimeError("本机专用端口被占用，未发送凭证")
        _connect(
            control + [
                "-M",
                "-fNT",
                "-o",
                "ExitOnForwardFailure=yes",
                "-o",
                "ServerAliveInterval=20",
                "-o",
                "ServerAliveCountMax=3",
                "-L",
                f"127.0.0.1:{FORWARD_PORT}:127.0.0.1:{SERVER_PORT}",
            ]
        ).check_returncode()


def prepare(release):
    info = remote(release, "start")
    tunnel("start")
    verified(info)
    return info


def main():
    global PORT, URL
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=[
            "start",
            "ticket",
            "images-ticket",
            "images-review",
            "open",
            "check",
            "stop",
            "setup",
            "add-key",
            "ensure",
        ],
        default="open",
        nargs="?",
    )
    parser.add_argument("--release")
    parser.add_argument("--server", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.server:
        PORT = SERVER_PORT
        URL = f"http://127.0.0.1:{PORT}"
        if args.action not in ("start", "ticket", "images-ticket", "stop", "ensure"):
            parser.error("不支持的服务操作")
        if args.action in ("ticket", "images-ticket") and sys.stdout.isatty():
            parser.error("一次性登录码仅供本地启动器使用")
        result = server_action(args.action)
        if args.action != "ensure":
            print(json.dumps(result))
        return
    if args.action == "ensure":
        parser.error("仅限本机服务使用")
    if args.action in ("ticket", "images-ticket"):
        parser.error("请使用 open 进入 Studio")
    if args.action == "add-key":
        from local_keys import main as capture

        sys.argv = [sys.argv[0]]
        capture()
        return
    ssh_host(HOST)
    release = (
        args.release
        or subprocess.check_output(
            ["git", "-C", str(BASE), "rev-parse", "--short", "HEAD"], text=True
        ).strip()
    )
    with lock(BRIDGE):
        if args.action == "stop":
            tunnel("stop")
            remote(release, "stop")
            print("已关闭 Recall 专用连接和服务，记忆仍保存在服务器上。")
            return
        info = prepare(release)
        if args.action in ("open", "check", "images-review"):
            review = args.action == "images-review"
            ticket = remote(release, "images-ticket" if review else "ticket")["ticket"]
            verified(info)
            if args.action in ("open", "images-review"):
                subprocess.run(
                    ["/usr/bin/open", URL + "/#" + ("images:" if review else "") + ticket],
                    check=True,
                )
                print("已向浏览器发送一次性登录链接，有效期 2 分钟。")
                return
            session = request("/v1/login", {"ticket": ticket})["token"]
            try:
                rights = request("/v1/capabilities", token=session)
                if rights["access"] != "studio" or (rights["member"], rights["project"]) != (
                    info["user"],
                    info["project"],
                ):
                    raise RuntimeError("登录校验未通过")
            finally:
                request("/v1/studio/logout", {}, session)
            print("一次性登录及退出验证通过。")
        print("Recall 已连接 · SSH · 本地向量 512 维 · " + release)
    if args.action == "setup":
        from onboard import guided

        guided()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("已退出")
    except RuntimeError as exc:
        sys.exit("Recall · " + str(exc))
    except (KeyError, OSError, ValueError, subprocess.SubprocessError):
        sys.exit("Recall · 未能完成操作，请核对服务、专用端口和文件权限")
