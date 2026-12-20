"""Reject known values on local input without loading the decryption key in Recall."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import threading
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar


def fingerprint(pepper, value):
    return hashlib.blake2b(value, key=pepper, digest_size=32, person=b"Recall-guard-v1").hexdigest()


def protected_file(p):
    s = p.lstat()
    if (
        not stat.S_ISREG(s.st_mode)
        or s.st_uid != os.geteuid()
        or s.st_mode & 0o077
        or s.st_size > 512
        or s.st_nlink != 1
    ):
        raise PermissionError("密钥检查文件不可用")
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        return f.read(513)


def configured():
    path = os.environ.get("RECALL_FILE_GUARD")
    if not path:
        return None
    try:
        root = Path(path)
        s = root.lstat()
        if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.geteuid() or s.st_mode & 0o077:
            raise ValueError()
        pepper = protected_file(root / "check.key")
        if len(pepper) != 32:
            raise ValueError()
        values = {}
        # Every current reference needs its matching rejection tag. Never open the encrypted file.
        for ref in (root.parent.parent / "Recall" / "vault").glob("*.recallkey"):
            uid = ref.stem
            if not re.fullmatch("[0-9a-f]{32}", uid):
                raise ValueError()
            length, tag = json.loads(protected_file(root / (uid + ".reject")))
            if (
                not isinstance(length, int)
                or not 1 <= length <= 4096
                or not re.fullmatch("[0-9a-f]{64}", tag)
            ):
                raise ValueError()
            values.setdefault(length, set()).add(tag)
        return pepper, values
    except (OSError, TypeError, KeyError, ValueError):
        raise PermissionError("无法检查受保护的凭据，已停止处理输入") from None


_scan = ContextVar("local_recall_guard", default=None)
_clean = OrderedDict()
_lock = threading.Lock()


@contextmanager
def local_scan():
    """One consistent marker set for a local read, checked again before releasing results."""
    if _scan.get() is not None:
        yield
        return
    markers = configured()
    tag = None
    if markers is not None:
        pepper, values = markers
        generation = repr(sorted((k, sorted(v)) for k, v in values.items())).encode()
        tag = hashlib.blake2b(generation, key=pepper, digest_size=32).digest()
    token = _scan.set((markers, tag))
    try:
        yield
        if markers != configured():
            raise PermissionError("凭据保护规则已改变，请重新检索。")
    finally:
        _scan.reset(token)


def local_context_tag(text):
    """Bind an automatic read's exact text to this validated set of rejection tags."""
    local = _scan.get()
    if not local or local[1] is None:
        return None
    # Keep these entries in a separate hash domain from the raw credential scan.
    return hashlib.blake2b(text.encode(), key=local[1], digest_size=32, person=b"Recall-auto-v1").digest()


def known(text):
    local = _scan.get()
    markers = local[0] if local else configured()
    if markers is None:
        return False
    pepper, values = markers
    data = text.encode()
    # Only a keyed digest of clean inputs is memoized, never a note, key or positive match.
    # Model dispatch and other unscoped calls continue to use a fresh, uncached scan.
    cacheable = local and len(data) >= 64
    if cacheable:
        key = hashlib.blake2b(data, key=local[1], digest_size=32).digest()
        with _lock:
            if key in _clean:
                _clean.move_to_end(key)
                return False
    for length, tags in values.items():
        for i in range(len(data) - length + 1):
            if fingerprint(pepper, data[i : i + length]) in tags:
                return True
    if cacheable:
        with _lock:
            _clean[key] = None
            if len(_clean) > 8192:
                _clean.popitem(last=False)
    return False
