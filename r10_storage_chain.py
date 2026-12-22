"""Authenticated, bounded, line-delta archives of new portable exports only."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat

import storage_capacity

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


FORMAT = b"Recall/R10/portable/1/"
LIMIT = 128 * 1024**2


def require(condition):
    if not condition:
        raise ValueError("位置、容量或快照链核验失败")


def folder(path):
    path = Path(path)
    require(path.is_absolute() and path.resolve(strict=True) == path)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077)
    return path


def destination(path):
    path = Path(path)
    require(path.name not in ("", ".", ".."))
    folder(path.parent)
    return path


def read(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
                and not info.st_mode & 0o077 and info.st_size <= LIMIT * 3)
        data = stream.read(info.st_size + 1)
        require(len(data) == info.st_size)
        return data


def create(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    info = os.fstat(fd)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        if os.path.samestat(path.lstat(), info):
            path.unlink()
        raise


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def check_volume(repo, volume):
    if volume is not None:
        volume = Path(volume)
        require(volume.is_absolute() and volume.resolve(strict=True) == volume and volume.is_mount()
                and repo.is_relative_to(volume) and repo.parent.stat().st_dev == volume.stat().st_dev)


@contextmanager
def locked(repo, key):
    require(type(key) is bytes and len(key) == 32)
    fd = os.open(folder(repo), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(os.path.samestat(os.fstat(fd), repo.lstat()))
        yield AESGCM(key)
    finally:
        os.close(fd)


def name(seq):
    return f"{seq:012d}.r10"


def _aad(seq):
    return FORMAT + name(seq).encode()


def _decrypt(cipher, seq, data):
    try:
        return json.loads(cipher.decrypt(data[:12], data[12:], _aad(seq)))
    except (ValueError, InvalidTag):
        raise ValueError("快照认证失败") from None


def _rebuild(rows, previous, size):
    require(type(size) is int and 0 < size <= LIMIT)
    parts = []
    for row in rows:
        if type(row) is int:
            require(0 <= row < len(previous))
            part = previous[row]
        else:
            require(type(row) is str)
            part = row.encode()
        size -= len(part)
        require(size >= 0)
        parts.append(part)
    require(size == 0)
    return parts


def load(repo, cipher, pin, *, _inspect_point=None):
    """Verify every retained point, including unchanged lines and their order.

    An internal audit must include prunable files that are still on disk.
    Its in-memory results are provisional until the full chain check returns.
    """
    names = sorted(p.name for p in repo.iterdir())
    require(names and all(re.fullmatch(r"[0-9]{12}\.r10", n) for n in names))
    first, last = int(names[0][:12]), int(names[-1][:12])
    require(first >= 1 and last-first+1 == len(names))
    tip = read(repo / names[-1])
    require(digest(tip) == pin)
    head = _decrypt(cipher, last, tip)
    keep = head["keep"]
    require(type(keep) is int and 2 <= keep <= 32)
    # Keep at least K points, including their nearest preceding checkpoint.
    start = max(0, (last-keep)//keep)*keep + 1
    require(first <= start)
    previous, link, obsolete = [], None, []
    for seq in range(first, last+1):
        path = repo / name(seq)
        blob = read(path)
        current = digest(blob)
        record = _decrypt(cipher, seq, blob)
        require(record["source"] == head["source"] and record["keep"] == keep
                and (seq == first or record["parent"] == link)
                and (seq != 1 or record["parent"] is None))
        link = current
        if seq < start:
            obsolete.append((path, current))
            if _inspect_point is None:
                continue
        # An interrupted prune may have removed the base of an obsolete
        # delta. Normal recovery can still use the next checkpoint, but
        # coverage of every file cannot be certified in that case.
        require(seq != first or (seq-1) % keep == 0)
        if (seq-1) % keep == 0:
            previous = []
        previous = _rebuild(record["rows"], previous, record["size"])
        require(digest(b"".join(previous)) == record["sha256"])
        if _inspect_point is not None:
            _inspect_point(seq, previous, seq < start)
    require(link == pin)
    return last, head, previous, obsolete


def append(repo, cipher, pin, source, data, keep, excluded):
    if pin is None:
        require(not any(repo.iterdir()))
        last, previous = 0, []
    else:
        last, head, previous, _ = load(repo, cipher, pin)
        require(head["source"] == source and head["keep"] == keep)
    seq = last + 1
    require(seq < 10**12 and 0 < len(data) <= LIMIT)
    full = last % keep == 0
    known = {} if full else {row: i for i, row in enumerate(previous)}
    rows = [known[row] if row in known else row.decode() for row in data.splitlines(keepends=True)]
    record = dict(parent=pin, source=source, keep=keep, sha256=digest(data), size=len(data),
                  excluded=excluded, rows=rows)
    nonce = os.urandom(12)
    blob = nonce + cipher.encrypt(nonce, encode(record), _aad(seq))
    new_pin = digest(blob)
    path = repo / name(seq)
    require(storage_capacity.disk_status(repo, required_bytes=len(blob))["status"] != "insufficient")
    create(path, blob)
    try:
        _, _, rebuilt, obsolete = load(repo, cipher, new_pin)
        require(b"".join(rebuilt) == data)
    except BaseException:
        if digest(read(path)) == new_pin:
            path.unlink()
        raise
    return dict(verified=True, pin=new_pin, sequence=seq, full=full, bytes=len(blob),
                reused=sum(type(r) is int for r in rows), prunable=len(obsolete), excluded=excluded)


def verify(repo, *, key, pin):
    repo = folder(repo)
    with locked(repo, key) as cipher:
        seq, head, _, obsolete = load(repo, cipher, pin)
        return dict(verified=True, sequence=seq, bytes=head["size"], prunable=len(obsolete))


def inventory(repo, *, key, pin):
    """Check an independent copy without opening a Store or disclosing any content."""
    repo = folder(repo)
    points = []

    def collect(seq, rows, prunable):
        points.append(dict(sequence=seq, prunable=prunable))

    with locked(repo, key) as cipher:
        seq, head, _, obsolete = load(repo, cipher, pin, _inspect_point=collect)
        keep = head["keep"]
        for point in points:
            point["full"] = (point["sequence"] - 1) % keep == 0
        return dict(verified=True, sequence=seq, keep=keep, prunable=len(obsolete),
                    coverage="selected_chain_only", points=points)


def prune(repo, *, key, pin):
    """Run only after the caller durably saved the new pin. Never delete an unknown file."""
    repo = folder(repo)
    with locked(repo, key) as cipher:
        _, _, _, obsolete = load(repo, cipher, pin)
        for path, expected in obsolete:
            require(digest(read(path)) == expected)
            path.unlink()
        load(repo, cipher, pin)
        return dict(verified=True, removed=len(obsolete))
