"""Owner enrollment and password storage. The web process never opens the vault."""

from __future__ import annotations

import runtime_config
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import fcntl
import getpass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import unicodedata
import warnings

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from local_keys import identity
from vault import Vault, canonical, exclusive, read_private, secure_dir

FILE = "studio-password.json"
SCHEME = "argon2id-v1"
LIFETIME = 600
HEX32 = re.compile(r"[0-9a-f]{32}")
HEX64 = re.compile(r"[0-9a-f]{64}")
# Only one memory-hard operation per process. The other endpoints stay responsive.
_hash_slot = threading.BoundedSemaphore(1)


class PasswordRule(ValueError):
    pass


class AlreadySet(Exception):
    pass


class Busy(Exception):
    pass


def binding(owner, project):
    return hashlib.sha256(canonical(["Recall Studio password v1", owner, project])).hexdigest()


def read_state(root, owner, project):
    """Missing, damaged or mismatched files must never start a fresh enrollment."""
    data = json.loads(read_private(root / "config" / FILE))
    if not isinstance(data, dict) or data.get("identity") != binding(owner, project):
        raise PermissionError("管理身份不匹配")
    if (
        set(data) == {"identity", "public", "ref"}
        and isinstance(data["public"], str)
        and HEX64.fullmatch(data["public"])
        and re.fullmatch(r"recall-key://[0-9a-f]{32}", str(data["ref"]))
    ):
        return data
    if (
        set(data) == {"identity", "scheme", "salt", "digest"}
        and data["scheme"] == SCHEME
        and isinstance(data["salt"], str)
        and HEX32.fullmatch(data["salt"])
        and isinstance(data["digest"], str)
        and HEX64.fullmatch(data["digest"])
    ):
        return data
    raise PermissionError("管理口令配置无效")


def provision(vault, create=False):
    """CLI-only pairing. It cannot issue a new setup key once the password exists."""
    root = vault.root
    owner, project = identity(root)
    path = root / "config" / FILE
    if create and not path.exists():
        private = Ed25519PrivateKey.generate()
        public = private.public_key().public_bytes_raw().hex()
        raw = ("rke_" + private.private_bytes_raw().hex()).encode()
        sealed = vault.seal(owner, project, raw, locked=True)
        record = dict(
            identity=binding(owner, project), public=public, ref="recall-key://" + sealed.stem
        )
        exclusive(path, canonical(record))
    data = read_state(root, owner, project)
    if "public" not in data:
        raise AlreadySet()
    info, raw = vault._open(data["ref"])
    if info != {"owner": owner, "project": project, "locked": True} or not re.fullmatch(
        rb"rke_[a-f0-9]{64}", raw
    ):
        raise PermissionError()
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(raw[4:].decode("ascii")))
    if not hmac.compare_digest(key.public_key().public_bytes_raw().hex(), data["public"]):
        raise PermissionError()
    return raw


def normalize(value):
    if not isinstance(value, str):
        raise PasswordRule("请填写管理口令。")
    value = unicodedata.normalize("NFC", value)
    if not value.strip():
        raise PasswordRule("管理口令不能为空或全是空格。")
    if any(unicodedata.category(c) in {"Cc", "Cs"} for c in value):
        raise PasswordRule("口令中不能含有换行、制表或无效字符。")
    return value


def checked_password(value, confirm):
    password = normalize(value)
    if not isinstance(confirm, str) or password != unicodedata.normalize("NFC", confirm):
        raise PasswordRule("两次输入的口令不一致，请重新确认。")
    simple = unicodedata.normalize("NFKC", password).casefold().strip()
    if (
        re.fullmatch(r"(.{1,12})\1+", simple)
        or re.fullmatch(
            r"(?:recall[ ._-]*studio|password|qwerty|administrator|letmein|admin|iloveyou|welcome|管理口令)[\d!@#$._-]*",
            simple,
        )
        or simple
        in {
            "123456789012345",
            "12345678901234567890",
            "qwertyuiopasdfghjkl",
            "abcdefghijklmnopqrstuvwxyz",
            "qwertyuiopasdfghjklzxcvbnm",
            "correct horse battery staple",
            "1234567890abcdef",
            "this is a password",
            "thisismypassword",
            "pleasechangeme123",
            "passwordpassword",
            "1234567890qwerty",
            "qwerty1234567890",
            "1234567890abcde",
            "1234567890abcdefg",
        }
    ):
        raise PasswordRule("这组口令太常见或重复过多，请换一句更难猜的话。")
    # Password setup must not reveal whether a value exists in the private vault.
    if re.search(r"rk[ase]_[a-zA-Z0-9_-]{32,}", password):
        raise PasswordRule("请勿将 Recall 接入密钥用作登录口令。")
    return password


def derive(password, salt, identity_hash):
    if not _hash_slot.acquire(blocking=False):
        raise Busy()
    try:
        return (
            Argon2id(
                salt=bytes.fromhex(salt),
                length=32,
                iterations=3,
                lanes=1,
                memory_cost=65536,
                ad=bytes.fromhex(identity_hash),
            )
            .derive(password.encode())
            .hex()
        )
    finally:
        _hash_slot.release()


@contextmanager
def write_lock(directory):
    secure_dir(directory)
    fd = os.open(
        directory / ".studio-password.lock",
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
        0o600,
    )
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
        ):
            raise PermissionError()
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def save_password(root, expected, value, confirm, *, recovery=False):
    owner, project = identity(root)
    if not recovery and "public" not in expected:
        raise AlreadySet()
    password = checked_password(value, confirm)
    salt = secrets.token_hex(16)
    new = {"identity": binding(owner, project), "scheme": SCHEME, "salt": salt}
    new["digest"] = derive(password, salt, new["identity"])
    config = root / "config"
    with write_lock(config):
        if read_state(root, owner, project) != expected:
            raise AlreadySet()
        fd, name = tempfile.mkstemp(dir=config, prefix=".password-pending-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(canonical(new))
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, config / FILE)
        finally:
            Path(name).unlink(missing_ok=True)
    return new


def verify_password(record, value):
    if "digest" not in record:
        raise PermissionError()
    try:
        candidate = normalize(value)
    except PasswordRule:
        raise PermissionError() from None
    if not hmac.compare_digest(derive(candidate, record["salt"], record["identity"]), record["digest"]):
        raise PermissionError()


def signature_message(origin, timestamp, nonce):
    return f"Recall Studio setup v1\n{origin}\n{timestamp}\n{nonce}".encode()


def validate_device(public, origin, data):
    if set(data) != {"time", "nonce", "signature"}:
        raise PermissionError()
    stamp, nonce, signature = data["time"], data["nonce"], data["signature"]
    if (
        type(stamp) is not int
        or abs(time.time() - stamp) > 90
        or not isinstance(nonce, str)
        or not HEX32.fullmatch(nonce)
        or not isinstance(signature, str)
        or not re.fullmatch(r"[a-f0-9]{128}", signature)
    ):
        raise PermissionError()
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public)).verify(
            bytes.fromhex(signature), signature_message(origin, stamp, nonce)
        )
    except InvalidSignature:
        raise PermissionError() from None
    return nonce


def fingerprint(value):
    return hashlib.sha256(value.encode("ascii")).digest()


@dataclass
class Enrollment:
    """One-process ephemeral challenges. Restarting clears codes, never the password."""

    nonces: dict = field(default_factory=dict, repr=False)
    codes: dict = field(default_factory=dict, repr=False)
    proofs: dict = field(default_factory=dict, repr=False)
    guard: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def expire(self):
        now = time.monotonic()
        for slots in (self.nonces, self.codes, self.proofs):
            for key in list(slots):
                if slots[key] <= now:
                    del slots[key]
        return now

    def issue(self, public, origin, data):
        nonce = validate_device(public, origin, data)
        with self.guard:
            now = self.expire()
            if nonce in self.nonces:
                raise PermissionError()
            if len(self.nonces) >= 60:
                raise Busy()
            self.nonces[nonce] = now + LIFETIME
            code = f"{secrets.randbelow(10**12):012d}"
            # Only the newest unused code is valid.
            self.codes = {fingerprint(code): now + LIFETIME}
            return code

    def claim(self, code):
        if not isinstance(code, str) or not re.fullmatch("[0-9]{12}", code):
            raise PermissionError()
        with self.guard:
            now = self.expire()
            if self.codes.pop(fingerprint(code), None) is None:
                raise PermissionError()
            proof = secrets.token_urlsafe(32)
            self.proofs[fingerprint(proof)] = now + LIFETIME
            return proof

    def permitted(self, proof):
        if not isinstance(proof, str) or not re.fullmatch("[a-zA-Z0-9_-]{43}", proof):
            return False
        with self.guard:
            self.expire()
            return fingerprint(proof) in self.proofs

    def discard(self, proof):
        if self.permitted(proof):
            with self.guard:
                self.proofs.pop(fingerprint(proof), None)

    def close(self):
        with self.guard:
            self.codes.clear()
            self.proofs.clear()
            self.nonces.clear()


def revoke_sessions(root):
    data = secure_dir(secure_dir(root) / "data") / "recall.sqlite"
    if data.is_symlink() or not data.is_file():
        raise FileNotFoundError()
    user, _ = identity(root)
    with closing(sqlite3.connect(data.resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        return db.execute(
            "DELETE FROM clients WHERE user=? AND access='studio' AND client GLOB 'Studio Web *'",
            (user,),
        ).rowcount


def main():
    os.umask(0o077)
    root = runtime_config.root()
    if sys.argv[1:] == ["--revoke-sessions"]:
        count = revoke_sessions(root)
        print("已撤销当前成员的浏览器会话", count)
        return
    if sys.argv[1:] == ["--native-pipe"] and not sys.stdin.isatty() and not sys.stdout.isatty():
        sys.stdout.buffer.write(provision(Vault()))
        return
    if sys.argv[1:] == ["--init"]:
        provision(Vault(), create=True)
        print("首次设置已准备好，请在受信任的 Mac 上完成配对。")
        return
    if sys.argv[1:] == ["--check"]:
        state = read_state(root, *identity(root))
        if "public" in state:
            provision(Vault())
            print("等待本人首次设置管理口令。")
        else:
            print("已设置管理口令。")
        return
    if sys.argv[1:] == ["--recover"] and sys.stdin.isatty() and sys.stderr.isatty():
        state = read_state(root, *identity(root))
        if "digest" not in state:
            raise PermissionError()
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = getpass.getpass("Recall 服务器 本机恢复 · 新管理口令  ")
        confirm = getpass.getpass("再次输入，确认后将退出所有网页登录  ")
        save_password(root, state, password, confirm, recovery=True)
        revoke_sessions(root)
        print("已更换管理口令，原网页登录已失效。")
        return
    raise ValueError()


if __name__ == "__main__":
    try:
        main()
    except AlreadySet:
        sys.exit("管理口令已经设置，首次设置入口已关闭。")
    except PasswordRule as e:
        sys.exit(str(e))
    except (Exception, KeyboardInterrupt):
        sys.exit("无法验证管理配置。请在 Recall 服务器 上核对身份、文件和权限。")
