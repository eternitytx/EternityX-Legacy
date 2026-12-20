"""Build and apply canonical private dossier deltas using two external manifest pins."""

import argparse
import ctypes
import json
import os
import re
import secrets
import signal
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

from dossier_export import _digest, _files, _json, _manifest
from dossier_restore import _directory, _load, _load_fd, _read, _require, _validate

FORMAT = "recall-dossier-delta/1"
LIMIT = 80 << 20


def _publish(parent, stage, name):
    # A normal POSIX rename may replace an existing empty directory.
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename, flag = libc.renameatx_np, 4  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        rename, flag = libc.renameat2, 1  # RENAME_NOREPLACE
    else:
        raise OSError("缺少独占重命名支持")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    if rename(parent, os.fsencode(stage), parent, os.fsencode(name), flag):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


@contextmanager
def _output(out):
    out = Path(out)
    _require(out.name and ".." not in out.parts)
    with _directory(out.parent, destination=True) as parent:
        stage = ".dossier-" + secrets.token_hex(16)
        os.mkdir(stage, mode=0o700, dir_fd=parent)
        try:
            fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            try:
                yield fd
            finally:
                os.close(fd)
            _publish(parent, stage, out.name)
        except BaseException:
            # Only our random staging directory is eligible for cleanup.
            shutil.rmtree(stage, dir_fd=parent)
            raise


def _write(fd, name, content):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=fd), "wb") as stream:
        stream.write(content)


def _order(items):
    return sorted(items, key=lambda n: (n["updated"], n["id"]), reverse=True)


def _snapshot(folder, pin, project, owner):
    items = _load(Path(folder), pin, project, owner)
    _require(items == _order(items))
    return {item["id"]: item for item in items}


def _changes(base, target, base_sha256, target_sha256, project, owner):
    changed = []
    for uid in sorted(target):
        new = target[uid]
        old = base.get(uid)
        if old == new:
            continue
        if old is not None:
            _require(new["revision"] > old["revision"] and new["updated"] >= old["updated"])
            _require(new["created"] == old["created"] and new["client"] == old["client"])
        changed.append(new)
    return dict(format=FORMAT, project=project, owner=owner,
                base_sha256=base_sha256, target_sha256=target_sha256,
                upsert=changed, remove=sorted(base.keys() - target.keys()))


def _summary(delta, count):
    return dict(count=count, upsert=len(delta["upsert"]), remove=len(delta["remove"]),
                base_sha256=delta["base_sha256"], target_sha256=delta["target_sha256"])


def create(base, target, out, *, base_sha256, target_sha256, project, owner):
    before = _snapshot(base, base_sha256, project, owner)
    after = _snapshot(target, target_sha256, project, owner)
    delta = _changes(before, after, base_sha256, target_sha256, project, owner)
    content = _json(delta)
    _require(len(content) <= LIMIT)
    with _output(out) as fd:
        _write(fd, "delta.json", content)
        _require(_read(fd, "delta.json", LIMIT) == content)
    return _summary(delta, len(after))


def rebuild(base, delta, out, *, base_sha256, target_sha256, project, owner):
    before = _snapshot(base, base_sha256, project, owner)
    _require(isinstance(target_sha256, str) and re.fullmatch("[a-f0-9]{64}", target_sha256))
    with _directory(Path(delta)) as fd:
        _require(os.listdir(fd) == ["delta.json"])
        raw = _read(fd, "delta.json", LIMIT)
    doc = json.loads(raw.decode("utf-8"))
    _require(type(doc) is dict and doc.get("format") == FORMAT)
    _require(doc.get("project") == project and doc.get("owner") == owner)
    _require(doc.get("base_sha256") == base_sha256 and doc.get("target_sha256") == target_sha256)
    _require(type(doc.get("remove")) is list)
    data = dict(version=1, project=project, owner=owner, items=doc.get("upsert"))
    _validate(data, project, owner)
    after = before.copy()
    for uid in doc["remove"]:
        _require(isinstance(uid, str) and uid in after)
        del after[uid]
    for item in doc["upsert"]:
        after[item["id"]] = item
    # Re-derive the unique minimal encoding. Reject duplicate keys, overlapping
    # operations, unchanged entries, extra fields and noncanonical bytes.
    expected = _changes(before, after, base_sha256, target_sha256, project, owner)
    _require(raw == _json(expected))
    data["items"] = _order(after.values())
    hashes = {name: _digest(content) for name, content in _files(data)}
    manifest = _manifest(hashes)
    _require(_digest(manifest) == target_sha256)
    with _output(out) as fd:
        for name, content in _files(data):
            _write(fd, name, content)
        _write(fd, "manifest.json", manifest)
        _load_fd(fd, target_sha256, project, owner)
    return _summary(expected, len(after))


def main(argv=None):
    parser = argparse.ArgumentParser(description="离线生成增量或重建私人项目档案")
    commands = parser.add_subparsers(dest="mode", required=True)
    for mode, second in (("create", "target"), ("rebuild", "delta")):
        cmd = commands.add_parser(mode)
        cmd.add_argument("base", type=Path)
        cmd.add_argument(second, type=Path)
        cmd.add_argument("--out", type=Path, required=True)
        for key in ("base-sha256", "target-sha256", "project", "owner"):
            cmd.add_argument("--" + key, required=True)
    args = vars(parser.parse_args(argv))
    operation = create if args.pop("mode") == "create" else rebuild
    try:
        result = operation(**args)
    except KeyboardInterrupt:
        parser.exit(130, "操作中断，请核对目标状态。\n")
    except FileExistsError:
        parser.exit(1, "目标已存在，拒绝覆盖。\n")
    except (ValueError, OSError, TypeError, RecursionError):
        parser.exit(1, "操作失败，请核对归属、版本、外部指纹、内容和隔离路径。\n")
    print(json.dumps(result))


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    main()
