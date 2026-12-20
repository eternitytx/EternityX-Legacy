"""Owner-only sealed reference files. Deliberately has no network or MCP interface."""

import runtime_config
import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from file_guard import fingerprint

ID = re.compile(r"[0-9a-f]{32}")
REF = re.compile(r"recall-key://([0-9a-f]{32})(?![a-zA-Z0-9])")
SLOT = "{keyfile}"
MAX_VALUE = 4096


def canonical(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def secure_dir(folder, create=False):
    if create:
        folder.mkdir(exist_ok=True, mode=0o700)
    s = folder.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.geteuid() or s.st_mode & 0o077:
        raise PermissionError("需要本人所有的 0700 私有目录")
    return folder


def read_private(path):
    secure_dir(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        s = os.fstat(fd)
        if (
            not stat.S_ISREG(s.st_mode)
            or s.st_uid != os.geteuid()
            or s.st_mode & 0o077
            or s.st_size > 32768
            or s.st_nlink != 1
        ):
            raise PermissionError("文件所有权、类型、权限或大小异常")
        return stream.read()


def exclusive(path, data):
    """Atomic create. Never replace an existing key or ciphertext."""
    secure_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".pending-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(tmp, path)
    finally:
        os.unlink(tmp)


def check_value(value):
    if not isinstance(value, bytes) or not value.strip() or len(value) > MAX_VALUE or b"\0" in value:
        raise ValueError("无效凭据")


class Vault:
    def __init__(self, base=None, *, initialize=False):
        home = runtime_config.profile() if base is None else Path(base)
        self.root = secure_dir(home / "Recall", initialize)
        self.directory = secure_dir(self.root / "vault", initialize)
        self.private = secure_dir(home / ".recall-keys", initialize)
        master = self.private / "vault-v1.key"
        if initialize and not master.exists():
            if any(self.directory.glob("*.recallkey")):
                raise PermissionError("已有密文，需先恢复对应解密钥匙")
            exclusive(master, secrets.token_bytes(32))
        key = read_private(master)
        if len(key) != 32:
            raise ValueError("解密钥匙校验失败")
        self._mac = hmac.digest(key, b"Recall/v1/keyed-identifiers", "sha256")
        self._aead = AESGCM(hmac.digest(key, b"Recall/v1/encryption", "sha256"))
        marker = self.private / "vault-v1.check"
        tag = self.tag(b"Recall/v1/check").encode()
        if initialize and not marker.exists() and not any(self.directory.glob("*.recallkey")):
            exclusive(marker, tag)
        if not hmac.compare_digest(read_private(marker), tag):
            raise PermissionError("解密钥匙不匹配")

    def tag(self, payload):
        return hmac.new(self._mac, payload, hashlib.sha256).hexdigest()

    def identify(self, owner, project, value, locked=False):
        check_value(value)
        return self.tag(b"id\0" + canonical([owner, project, bool(locked)]) + b"\0" + value)[:32]

    def resolve(self, ref):
        ref = str(ref)
        if m := REF.fullmatch(ref):
            return self.directory / (m[1] + ".recallkey")
        p = Path(ref).expanduser()
        if p.parent != self.directory or p.suffix != ".recallkey" or not ID.fullmatch(p.stem):
            raise ValueError("仅接受本库的加密文件或 recall-key 引用")
        return p

    def seal(self, owner, project, value, locked=False):
        uid = self.identify(owner, project, value, locked)
        p = self.resolve("recall-key://" + uid)
        head = dict(v=1, id=uid)
        payload = dict(
            owner=owner, project=project, locked=bool(locked), value=base64.b64encode(value).decode()
        )
        if not p.exists():
            nonce = secrets.token_bytes(12)
            sealed = self._aead.encrypt(nonce, canonical(payload), canonical(head))
            exclusive(p, canonical(dict(head, box=base64.b64encode(nonce + sealed).decode())) + b"\n")
        self.verify(p, owner, project, value, locked)
        self._register(uid, value)
        return p

    def _register(self, uid, value):
        root = secure_dir(self.private / "reject", True)
        pepper = root / "check.key"
        if not pepper.exists():
            if any(root.glob("*.reject")):
                raise PermissionError("检查密钥不匹配")
            exclusive(pepper, secrets.token_bytes(32))
        check = canonical([len(value), fingerprint(read_private(pepper), value)])
        tag = root / (uid + ".reject")
        if not tag.exists():
            exclusive(tag, check)
        if not hmac.compare_digest(read_private(tag), check):
            raise PermissionError("凭据检查失败")

    def guards(self):
        root = secure_dir(self.private / "reject", True)
        if not (root / "check.key").exists() and not any(root.glob("*.reject")):
            exclusive(root / "check.key", secrets.token_bytes(32))
        for f in self.directory.glob("*.recallkey"):
            _, value = self._open(f)
            self._register(f.stem, value)

    def _open(self, ref):
        p = self.resolve(ref)
        box = json.loads(read_private(p))
        raw = base64.b64decode(box.pop("box"), validate=True)
        if box != dict(v=1, id=p.stem):
            raise PermissionError("引用文件身份不符")
        payload = json.loads(self._aead.decrypt(raw[:12], raw[12:], canonical(box)))
        value = base64.b64decode(payload.pop("value"), validate=True)
        if self.identify(**payload, value=value) != p.stem:
            raise PermissionError("密文校验失败")
        return payload, value

    def verify(self, ref, owner, project, value, locked=False):
        info, actual = self._open(ref)
        if info != dict(owner=owner, project=project, locked=bool(locked)) or not hmac.compare_digest(
            value, actual
        ):
            raise ValueError("来源与密文不一致")

    def check(self, ref):
        return self._open(ref)[0]

    def authorize(self, ref, argv, action):
        """Pin exact invocation, working directory and executable bytes to this one reference."""
        p = self.resolve(ref)
        info = self.check(p)
        if info["locked"]:
            raise PermissionError("资料归属待核，禁止调用")
        if len(argv) < 2 or argv.count(SLOT) != 1 or not Path(argv[0]).is_absolute():
            raise ValueError("请给出绝对程序路径，参数中保留一个独立的 {keyfile}")
        exe = Path(argv[0]).resolve(strict=True)
        if not exe.is_file() or not os.access(exe, os.X_OK):
            raise PermissionError("需要可执行的本机程序")
        with exe.open("rb") as fh:
            binary = hashlib.file_digest(fh, "sha256").hexdigest()
        spec = canonical(dict(id=p.stem, exe=str(exe), binary=binary, args=argv, cwd=os.getcwd()))
        approval = self.private / (p.stem + ".allow")
        signature = self.tag(b"grant\0" + spec).encode()
        if action == "allow":
            if not approval.exists():
                exclusive(approval, signature)
        if (
            action not in ("allow", "run")
            or not approval.exists()
            or not hmac.compare_digest(read_private(approval), signature)
        ):
            raise PermissionError("未授权该程序、参数和工作目录，或程序已更新")
        return exe

    def model_binding(self, ref, url, model, *, allow=False):
        """This is the only network purpose. Pin the complete endpoint and model."""
        from assist import Assistant

        checked = Assistant.config({"RECALL_ASSIST_URL": url, "RECALL_ASSIST_MODEL": model})
        if not checked or (checked.url, checked.model) != (url, model):
            raise ValueError("模型配置无效")
        p = self.resolve(ref)
        if self.check(p)["locked"]:
            raise PermissionError("待核凭据不能使用")
        sig = self.tag(b"assistant-v1\0" + canonical([p.stem, url, model])).encode()
        approval = self.private / (p.stem + ".model.allow")
        if allow and not approval.exists():
            exclusive(approval, sig)
        if not approval.exists() or not hmac.compare_digest(read_private(approval), sig):
            raise PermissionError("没有绑定该地址和模型")

    def model_headers(self, ref, url, model):
        self.model_binding(ref, url, model)
        _, value = self._open(ref)
        if not re.fullmatch(rb"[!-~]{1,4096}", value):
            raise ValueError("此凭据不能用于模型服务")
        return {"Authorization": "Bearer " + value.decode("ascii")}

    def revoke(self, ref):
        p = self.resolve(ref)
        (self.private / (p.stem + ".allow")).unlink(missing_ok=True)
        (self.private / (p.stem + ".model.allow")).unlink(missing_ok=True)

    def run(self, ref, argv, output):
        executable = self.authorize(ref, argv, "run")
        _, value = self._open(ref)
        # This is a sequential read-only file; no plaintext is placed on disk or in argv/env.
        read_fd, write_fd = os.pipe()
        try:
            with os.fdopen(write_fd, "wb") as pipe:
                pipe.write(value)
            cmd = [("/dev/fd/" + str(read_fd)) if x == SLOT else x for x in argv]
            env = {
                "HOME": str(Path.home()),
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "LANG": "en_US.UTF-8",
            }
            with subprocess.Popen(
                cmd,
                executable=str(executable),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                pass_fds=(read_fd,),
            ) as parent:
                os.close(read_fd)
                read_fd = -1
                stream_masked(parent.stdout, output, value)
                return parent.wait()
        finally:
            if read_fd != -1:
                os.close(read_fd)


def stream_masked(stream, output, value):
    """Suppress accidental exact echoes, including a match split across two reads."""
    buf = b""
    while chunk := stream.read1(32768):
        buf += chunk
        while (i := buf.find(value)) >= 0:
            output.write(buf[:i] + b"********")
            buf = buf[i + len(value) :]
        n = max(0, len(buf) - len(value) + 1)
        output.write(buf[:n])
        buf = buf[n:]
        output.flush()
    output.write(buf)
    output.flush()


def prompt(dialog):
    if dialog:
        script = 'text returned of (display dialog "保存到 Recall 私有密钥库" default answer "" with hidden answer buttons {"取消","保存"} default button "保存" cancel button "取消")'
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", script],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
        )
        return result.stdout.removesuffix(b"\n")
    if not sys.stdin.isatty():
        raise PermissionError("请在本机终端使用隐藏输入")
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("密钥（输入不显示）：").encode()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(
        description="只接受受保护的 Recall 文件，永不显示原值", allow_abbrev=False
    )
    subs = parser.add_subparsers(dest="action", required=True)
    subs.add_parser("init")
    subs.add_parser("guards")
    subs.add_parser("allow-model")
    add = subs.add_parser("add")
    add.add_argument("--owner", required=True)
    add.add_argument("--project", required=True)
    channel = add.add_mutually_exclusive_group()
    channel.add_argument("--dialog", action="store_true")
    channel.add_argument("--pipe", action="store_true")
    for action in ("check", "allow", "run", "revoke"):
        sub = subs.add_parser(action)
        sub.add_argument("ref")
        if action in ("allow", "run"):
            sub.add_argument("cmd", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    vault = Vault(initialize=args.action == "init")
    if args.action in ("init", "guards"):
        vault.guards()
        print("本机密钥库已就绪")
        return 0
    if args.action == "allow-model":
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise PermissionError()
        from preview import assist_options
        from assist import Assistant

        config = assist_options(vault.root / "config")
        agent = Assistant.config(config)
        if not agent or not agent.key_path:
            raise ValueError()
        ref = vault.resolve(agent.key_path)
        print("以下服务将收到这份凭据。请核对完整地址和模型。")
        print(canonical(dict(endpoint=agent.url, model=agent.model, file=ref.name)).decode())
        if input("输入 ALLOW 确认：") != "ALLOW":
            return 1
        vault.model_binding(ref, agent.url, agent.model, allow=True)
        print("此模型已绑定。每次发送正文仍需确认。")
        return 0
    if args.action == "add":
        if not all(
            re.fullmatch(r"[\w. @-]{1,64}", v) and v.strip() == v for v in [args.owner, args.project]
        ):
            raise ValueError("名称无效")
        if args.pipe and sys.stdin.isatty():
            raise PermissionError("禁止在控制台明文输入")
        raw = sys.stdin.buffer.read(MAX_VALUE + 1) if args.pipe else prompt(args.dialog)
        p = vault.seal(args.owner, args.project, raw)
        print(f"recall-key://{p.stem}\n{p}")
        return 0
    if args.action == "check":
        info = vault.check(args.ref)
        print("引用完好 · " + ("隔离中" if info["locked"] else "已加密"))
    elif args.action == "revoke":
        vault.revoke(args.ref)
        print("已撤销程序及模型绑定")
    elif args.action == "allow":
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise PermissionError("请在交互终端确认绑定")
        print("程序将读到原值，请核对完整命令和工作目录。仅授权可信程序。")
        print(
            canonical(
                dict(ref=vault.resolve(args.ref).stem, command=args.cmd, cwd=os.getcwd())
            ).decode()
        )
        if input("输入 ALLOW 确认：") != "ALLOW":
            return 1
        vault.authorize(args.ref, args.cmd, "allow")
        print("已绑定。更换程序需先 revoke")
    else:
        return vault.run(args.ref, args.cmd, sys.stdout.buffer)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        sys.exit("已取消")
    except Exception:
        sys.exit("无法完成操作。请检查密文、权限、归属状态及程序绑定。")
