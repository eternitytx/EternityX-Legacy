"""Explicit, local-only source journal. Never invoke document text or fetch history."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import sys

if __package__:
    from . import r10_documents as documents
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import r10_documents as documents


class Refused(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise Refused(reason)


def directory(path):
    require(path.is_absolute() and path.anchor == "/" and ".." not in path.parts, "unsafe_directory")
    # Darwin can reject links throughout the path in one syscall, without
    # requesting read access to directories above the granted root.
    if hasattr(os, "O_NOFOLLOW_ANY"):
        return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW_ANY)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def owner(info):
    return info.st_uid == os.getuid() and not info.st_mode & 0o022


def root_id(root):
    fd = directory(root)
    try:
        info = os.fstat(fd)
        require(owner(info), "unsafe_root")
        return f"{info.st_dev}:{info.st_ino}"
    finally:
        os.close(fd)


def file_bytes(root, name, binding):
    fd = directory(root)
    try:
        info = os.fstat(fd)
        require(owner(info) and binding == f"{info.st_dev}:{info.st_ino}", "root_changed")
        for part in name.split("/")[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
            require(owner(os.fstat(fd)), "unsafe_directory")
        doc = os.open(name.split("/")[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(doc, "rb") as stream:
            before = os.fstat(doc)
            require(stat.S_ISREG(before.st_mode) and owner(before) and before.st_nlink == 1, "unsafe_file")
            require(0 < before.st_size <= documents.MAX_BYTES, "file_limit")
            raw = stream.read(documents.MAX_BYTES + 1)
            after = os.fstat(doc)
            require(len(raw) == before.st_size == after.st_size and before.st_ctime_ns == after.st_ctime_ns,
                    "file_changed")
            return raw
    finally:
        os.close(fd)


def fingerprint(raw):
    return hashlib.sha256(raw).hexdigest()


def live_file(row):
    name = row["name"]
    require(name.isprintable() and "\\" not in name and all(p not in ("", ".", "..") for p in name.split("/")),
            "unsafe_file")
    require(Path(name).suffix.lower() in (".md", ".markdown", ".txt", ".docx", ".xlsx", ".pdf"),
            "unsupported_file")
    return file_bytes(Path(row["root"]), name, row["binding"])


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS sources(
        source TEXT PRIMARY KEY, kind TEXT NOT NULL, epoch TEXT, cursor INTEGER,
        root TEXT, name TEXT, binding TEXT, fingerprint TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS parts(
        source TEXT NOT NULL, location TEXT NOT NULL, content TEXT NOT NULL,
        PRIMARY KEY(source,location))""")


def grant(db, state, source, row, action, options):
    kind = "feed" if action == "allow-feed" else "file"
    require(not row or not row["epoch"] and row["kind"] == kind, "revoke_first_or_change_source")
    epoch = secrets.token_hex(16)
    head = root = name = binding = None
    if kind == "feed":
        head = options["head"]
        require(type(head) is int and 0 <= head < 2**63 and (not row or head >= row["cursor"]), "bad_head")
    else:
        root = Path(options["root"])
        require(not state.is_relative_to(root) and not root.is_relative_to(state), "overlapping_directories")
        name = options["file"]
        binding = root_id(root)
        # Authorize the path, not an inode. Ordinary atomic editor saves remain possible.
        live_file(dict(root=root, name=name, binding=binding))
        root = str(root)
    db.execute("DELETE FROM parts WHERE source=?", (source,))
    db.execute("INSERT OR REPLACE INTO sources VALUES(?,?,?,?,?,?,?,NULL)",
               (source, kind, epoch, head, root, name, binding))
    return dict(status="authorized", epoch=epoch, cursor=head)


def push(db, source, row, batch):
    require(isinstance(batch, dict) and set(batch) == {"epoch", "after", "items"}
            and batch["epoch"] == row["epoch"], "wrong_grant")
    after, items = batch["after"], batch["items"]
    require(type(after) is int and 0 <= after <= row["cursor"] and isinstance(items, list)
            and 1 <= len(items) <= 128 and after + len(items) < 2**63, "cursor_gap")
    total = 0
    for seq, item in enumerate(items, after + 1):
        require(isinstance(item, dict) and set(item) == {"seq", "text"} and type(item["seq"]) is int
                and item["seq"] == seq, "non_contiguous")
        text = item["text"]
        require(isinstance(text, str) and text.strip() and "\0" not in text
                and len(text.encode()) <= 16384, "invalid_item")
        total += len(text.encode())
        require(total <= documents.MAX_TEXT, "batch_limit")
        loc = f"message:{seq}"
        if seq <= row["cursor"]:
            old = db.execute("SELECT content FROM parts WHERE source=? AND location=?", (source, loc)).fetchone()
            require(old and old[0] == text, "history_or_conflict")
        else:
            db.execute("INSERT INTO parts VALUES(?,?,?)", (source, loc, text))
    cursor = max(row["cursor"], after + len(items))
    db.execute("UPDATE sources SET cursor=? WHERE source=?", (cursor, source))
    return dict(status="duplicate" if cursor == row["cursor"] else "recorded", cursor=cursor)


def withdraw(db, source):
    db.execute("DELETE FROM parts WHERE source=?", (source,))
    db.execute("UPDATE sources SET fingerprint=NULL WHERE source=?", (source,))


def refresh(db, source, row, action):
    try:
        raw = live_file(row)
        digest = fingerprint(raw)
        if digest == row["fingerprint"]:
            return dict(status="unchanged", fingerprint=digest)
        require(action == "refresh", "needs_refresh")
        parts = documents.parse(Path(row["name"]).suffix.lower(), raw)
        require(raw == live_file(row), "file_changed")
    except Exception as exc:
        # Commit the withdrawal even when a file vanished or parsing failed.
        withdraw(db, source)
        code = str(exc)
        if not isinstance(exc, ValueError) or not re.fullmatch("[a-z_]{1,40}", code):
            code = "file_unavailable"
        return dict(status="withdrawn", error=code)
    withdraw(db, source)
    db.executemany("INSERT INTO parts VALUES(?,?,?)", ((source, loc, text) for loc, text in parts))
    db.execute("UPDATE sources SET fingerprint=? WHERE source=?", (digest, source))
    return dict(status="changed" if row["fingerprint"] else "new", fingerprint=digest, count=len(parts))


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "duplicate_field")
    return dict(pairs)


def execute(state, source, action, **options):
    """Local trusted caller, one owner per private state. No authorization by name alone."""
    require(re.fullmatch("[a-zA-Z0-9_-]{1,64}", source), "invalid_source")
    # Never wait for a slow producer while holding the database write lock.
    if action == "push" and "batch" not in options:
        raw = sys.stdin.buffer.read((1 << 20) + 1)
        require(len(raw) <= 1 << 20, "batch_limit")
        options["batch"] = json.loads(raw.decode("utf8"), object_pairs_hook=unique)
    state = Path(state)
    root_id(state)
    require(stat.S_IMODE(state.stat().st_mode) == 0o700, "private_state_required")
    path = state / "sources.sqlite"
    granting = action in ("allow-feed", "allow-file")
    if not os.path.lexists(path):
        require(granting and not any(state.iterdir()), "no_grant")
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    for suffix in ("", "-wal", "-shm", "-journal"):
        child = Path(str(path) + suffix)
        if os.path.lexists(child):
            info = child.lstat()
            require(owner(info) and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                    and not info.st_mode & 0o077, "unsafe_state")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA secure_delete=ON")
        db.execute("BEGIN IMMEDIATE")
        if granting:
            schema(db)
        row = db.execute("SELECT * FROM sources WHERE source=?", (source,)).fetchone()
        if granting:
            return grant(db, state, source, row, action, options)
        require(row and row["epoch"], "no_grant")
        if "expected_epoch" in options:
            require(options["expected_epoch"] == row["epoch"], "wrong_grant")
        if action == "cursor":
            require(row["kind"] == "feed", "wrong_source")
            return dict(status="ok", cursor=row["cursor"])
        if action == "revoke":
            withdraw(db, source)
            db.execute("UPDATE sources SET epoch=NULL, root=NULL, name=NULL, binding=NULL WHERE source=?", (source,))
            return dict(status="revoked")
        if action == "push":
            require(row["kind"] == "feed", "wrong_source")
            return push(db, source, row, options["batch"])
        require(action == "read" or action == "refresh" and row["kind"] == "file", "wrong_source")
        if row["kind"] == "file":
            result = refresh(db, source, row, action)
            if action == "refresh" or "error" in result:
                return result
        offset = options.get("offset", 0)
        require(type(offset) is int and 0 <= offset < 2**63, "invalid_offset")
        parts = db.execute("""SELECT location,content FROM parts WHERE source=?
                              ORDER BY rowid LIMIT 64 OFFSET ?""", (source, offset))
        return dict(status="ok", trusted=False, cursor=row["cursor"], fingerprint=row["fingerprint"],
                    items=[dict(part) for part in parts])


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--state", required=True)
    parser.add_argument("--source", required=True)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("allow-feed").add_argument("--head", required=True, type=int)
    file = commands.add_parser("allow-file")
    file.add_argument("--root", required=True)
    file.add_argument("--file", required=True)
    commands.add_parser("read").add_argument("--offset", type=int, default=0)
    for option in ("push", "cursor", "refresh", "revoke"):
        commands.add_parser(option)
    try:
        response = execute(**vars(parser.parse_args()))
    except Refused as exc:
        response = dict(error=str(exc))
    except Exception:
        response = dict(error="invalid_input_or_storage")
    print(json.dumps(response))
    sys.exit(int("error" in response))
