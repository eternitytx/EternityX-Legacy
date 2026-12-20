"""Offline rehearsal for a pinned, single-owner Recall dossier v1 export."""

import argparse
import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import stat
from contextlib import contextmanager
from pathlib import Path

import dossier
from dossier_export import NOTE, RECORD, ReadOnlyStore, _digest, _files, _manifest
from memory import Store, secret


def _require(ok):
    if not ok:
        raise ValueError("归档格式、内容或归属不符")


def _private(info):
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PermissionError("仅接受本人私有目录与文件")


@contextmanager
def _directory(path, *, destination=False):
    # Traverse each component without resolving links, including dangling links.
    _require(".." not in path.parts and path.anchor != "//")
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open(path.anchor or ".", flags)
    try:
        for part in path.parts[1:] if path.anchor else path.parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        _private(os.fstat(fd))
        if destination:
            absolute = path.absolute()
            for ancestor in (absolute, *absolute.parents):
                for marker in ("recall.sqlite", "vectors.sqlite", "manifest.json", "delta.json"):
                    try:
                        (ancestor / marker).lstat()
                    except FileNotFoundError:
                        continue
                    raise PermissionError("请在资料库和归档之外演练")
        yield fd
    finally:
        os.close(fd)


def _read(fd, name, limit):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as src:
        info = os.fstat(src.fileno())
        _private(info)
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit)
        content = src.read(limit + 1)
        _require(len(content) == info.st_size)
        return content


def _name(value):
    _require(isinstance(value, str) and re.fullmatch(r"[\w. @-]{1,64}", value))
    _require(value.strip() and value == value.strip() and not secret(value))


def _validate(data, project, owner):
    _name(project)
    _name(owner)
    _require(type(data) is dict and set(data) == {"version", "project", "owner", "items"})
    _require(type(data["version"]) is int and data["version"] == 1)
    _require(data["project"] == project and data["owner"] == owner)
    _require(type(data["items"]) is list)
    for item in data["items"]:
        _require(type(item) is dict and set(item) == {*NOTE, "record"})
        _require(all(isinstance(item[k], str) for k in NOTE if k != "revision"))
        _require(item["owner"] == owner and item["scope"] == "private" and item["status"] == "active")
        _name(item["client"])
        _require(re.fullmatch(r"[a-f0-9]{32}", item["id"]))
        _require(type(item["revision"]) is int and 1 <= item["revision"] < 2**63 - 1)
        _require(item["kind"] in ("fact", "preference", "decision", "experience", "event", "entity"))
        for field, limit in (("title", 100), ("body", 4000)):
            text = item[field]
            _require(0 < len(text) <= limit and text == text.strip())
            _require(not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]|recall-key://|\.recallkey|/Users/|/home/", text, re.I))
        _require(not secret(item["title"] + " " + item["body"]))
        for field in ("created", "updated"):
            value = item[field]
            date = dt.datetime.fromisoformat(value)
            _require(date.tzinfo == dt.timezone.utc and date.isoformat(timespec="milliseconds") == value)
        _require(item["created"] <= item["updated"])
        meta = item["record"]
        _require(type(meta) is dict and set(meta) == set(RECORD))
        _require(meta["certainty"] in ("reported", "confirmed"))
        if meta["certainty"] == "confirmed":
            _require(isinstance(meta["evidence"], str) and meta["evidence"].strip())
        reported = dict(meta, certainty="reported")
        actor = {"private": True, "access": "read"}
        _require(dossier.validate(reported, actor, "private", secret) == reported)


def _load(folder, sha256, project, owner):
    _require(isinstance(sha256, str) and re.fullmatch("[a-f0-9]{64}", sha256))
    with _directory(folder) as fd:
        return _load_fd(fd, sha256, project, owner)


def _load_fd(fd, sha256, project, owner):
    manifest = _read(fd, "manifest.json", 8 << 20)
    _require(_digest(manifest) == sha256)
    raw = _read(fd, "dossier.json", 64 << 20)
    data = json.loads(raw.decode("utf-8"))
    _validate(data, project, owner)
    # Only names generated from validated unique IDs ever reach open().
    hashes = {}
    for name, content in _files(data):
        actual = raw if name == "dossier.json" else _read(fd, name, 128 << 10)
        _require(actual == content)
        hashes[name] = _digest(content)
    _require(manifest == _manifest(hashes))
    _require(set(os.listdir(fd)) == {*hashes, "manifest.json"})
    return data["items"]


def _populate(root, project, items):
    store = Store(root, None)
    with store.db(True) as db:
        for item in items:
            note = {key: item[key] for key in NOTE}
            note.update(project=project, related="[]", origin="", idem=None)
            db.execute(
                """INSERT INTO notes(id,project,owner,client,title,body,kind,scope,status,
                   related,revision,created,updated,idem,origin) VALUES
                   (:id,:project,:owner,:client,:title,:body,:kind,:scope,:status,
                   :related,:revision,:created,:updated,:idem,:origin)""",
                note,
            )
            key = note["id"], note["revision"]
            db.execute(
                "INSERT INTO revisions(note,revision,record,actor) VALUES(?,?,?,?)",
                (*key, json.dumps(note, ensure_ascii=False), "dossier-restore"),
            )
            db.execute(
                "INSERT INTO project_records(note,revision,payload) VALUES(?,?,?)",
                (*key, json.dumps(item["record"], ensure_ascii=False)),
            )


def _check(root, project, owner, items):
    store = ReadOnlyStore(root)
    with store.db() as db:
        _require(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
        _require(db.execute("PRAGMA foreign_key_check").fetchone() is None)
        for table in ("clients", "members", "network_grants"):
            _require(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is None)
        for table in ("notes", "revisions", "project_records"):
            _require(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == len(items))
    actor = dict(user=owner, project=project, private=True, access="read")
    actual = dossier.current(store, actor)["items"]
    expected = [dict(item, related=[]) for item in items]
    _require(actual == sorted(expected, key=lambda n: (n["updated"], n["id"]), reverse=True))


def restore(folder, target, *, sha256, project, owner):
    """Require trusted external pins and an exclusive, private offline workspace."""
    target = Path(target)
    _require(target.name and target.name != ".." and ".." not in target.parts)
    items = _load(Path(folder), sha256, project, owner)
    downgraded = 0
    for item in items:
        if item["record"]["certainty"] == "confirmed":
            item["record"]["certainty"] = "reported"
            downgraded += 1
    with _directory(target.parent, destination=True) as parent:
        # Exclusive mkdir must precede the cleanup scope. Never remove a pre-existing path.
        os.mkdir(target.name, mode=0o700, dir_fd=parent)
        try:
            _populate(target, project, items)
            for name in ("recall.sqlite", "vectors.sqlite"):
                (target / name).chmod(0o600)
            _check(target, project, owner, items)
        except BaseException:
            shutil.rmtree(target.name, dir_fd=parent)
            raise
    return {"count": len(items), "downgraded": downgraded, "manifest_sha256": sha256}


def main(argv=None):
    parser = argparse.ArgumentParser(description="仅在全新目录演练恢复当前私人项目档案，全部按自述处理")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    for key in ("sha256", "project", "owner"):
        parser.add_argument("--" + key, required=True)
    args = parser.parse_args(argv)
    try:
        result = restore(args.folder, args.out, sha256=args.sha256, project=args.project, owner=args.owner)
    except FileExistsError:
        parser.exit(1, "目标已存在，拒绝覆盖。\n")
    except (ValueError, TypeError, OSError, sqlite3.Error, RecursionError):
        parser.exit(1, "演练失败，请核对外部指纹、归属、归档内容及隔离路径权限。\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
