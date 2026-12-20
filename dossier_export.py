"""Local-only, scoped project dossier export and offline integrity check."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
from contextlib import closing, contextmanager
from pathlib import Path

from memory import Store, secret

NOTE = (
    "id",
    "title",
    "body",
    "kind",
    "owner",
    "client",
    "scope",
    "status",
    "revision",
    "created",
    "updated",
)
RECORD = ("topic", "stage", "evidence", "branch", "certainty")
STAGES = {
    "unknown": "未知",
    "proposed": "提议",
    "decided": "已决定",
    "implemented": "已开发",
    "tested": "已测试",
    "released": "已发布",
    "accepted": "已验收",
}
CERTAINTY = {"reported": "自述", "confirmed": "人工确认"}
FORMAT = "recall-dossier/1"


class ReadOnlyStore(Store):
    """Do not initialize a schema, migrate clients or rebuild an index during export."""

    def __init__(self, root):
        self.root = Path(root)

    @contextmanager
    def db(self, write=False):
        if write:
            raise PermissionError()
        uri = (self.root / "recall.sqlite").resolve(strict=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            yield db


def _payload(home, config):
    import dossier

    with os.fdopen(os.open(config, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        info = os.fstat(src.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or info.st_size > 65536
        ):
            raise PermissionError()
        token = json.load(src)["token"]
    if not isinstance(token, str) or not token:
        raise PermissionError()
    store = ReadOnlyStore(home)
    actor = store.auth(token)
    if not actor["private"] or actor["access"] not in ("read", "write"):
        raise PermissionError()
    result = dossier.current(store, actor)
    if result["version"] != 1:
        raise ValueError()

    def check(fields):
        if any(not isinstance(v, str) for v in fields):
            raise ValueError()
        text = "\n".join(fields)
        if token in text or secret(text):
            raise ValueError()

    check([actor["project"], actor["user"]])
    items = []
    for raw in result["items"]:
        if raw["owner"] != actor["user"] or raw["status"] != "active" or raw["scope"] != "private":
            raise PermissionError()
        item = {k: raw[k] for k in NOTE}
        item["record"] = {k: raw["record"][k] for k in RECORD}
        if type(item["revision"]) is not int:
            raise ValueError()
        check([raw[k] for k in NOTE if k != "revision"] + list(item["record"].values()))
        items.append(item)
    data = {"version": 1, "project": actor["project"], "owner": actor["user"], "items": items}
    return data


def _json(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def _markdown(item):
    # Only static headings are markup. Even embedded HTML and code fences remain text.
    r = item["record"]
    fields = (
        ("主题", r["topic"]),
        ("标题", item["title"]),
        ("正文", item["body"]),
        ("阶段", STAGES[r["stage"]]),
        ("确认程度", CERTAINTY[r["certainty"]]),
        ("证据", r["evidence"]),
        ("分支", r["branch"]),
        ("作者", item["owner"]),
        ("来源客户端", item["client"]),
        ("更新时间", item["updated"]),
        ("记忆编号", item["id"]),
        ("修订", str(item["revision"])),
    )
    parts = ["# Recall 项目记录"]
    for heading, value in fields:
        literal = "\n".join("    " + line for line in (value or "未提供").splitlines())
        parts.append(f"## {heading}\n\n{literal}")
    return ("\n\n".join(parts) + "\n").encode()


def _files(data):
    if data["version"] != 1:
        raise ValueError()
    yield "dossier.json", _json(data)
    seen = set()
    for item in data["items"]:
        uid = item["id"]
        if not re.fullmatch("[a-f0-9]{32}", uid) or uid in seen:
            raise ValueError()
        seen.add(uid)
        yield uid + ".md", _markdown(item)


def _digest(content):
    return hashlib.sha256(content).hexdigest()


def _manifest(files):
    return _json({"format": FORMAT, "count": len(files) - 1, "sha256": files})


def _write(path, content):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(content)


def export(home, config, out):
    data = _payload(home, config)
    out.mkdir(mode=0o700, exist_ok=False)
    # Write the manifest last. An interrupted export never looks complete.
    files = {}
    for name, content in _files(data):
        _write(out / name, content)
        files[name] = _digest(content)
    manifest = _manifest(files)
    _write(out / "manifest.json", manifest)
    return verify(out, _digest(manifest))


def verify(folder, expected=None):
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError()
    names = set()
    for p in folder.iterdir():
        if not stat.S_ISREG(p.lstat().st_mode):
            raise ValueError()
        names.add(p.name)
    manifest = (folder / "manifest.json").read_bytes()
    checksum = _digest(manifest)
    if expected is not None and expected != checksum:
        raise ValueError()
    data = json.loads((folder / "dossier.json").read_bytes())
    files = {}
    for name, content in _files(data):
        if (folder / name).read_bytes() != content:
            raise ValueError()
        files[name] = _digest(content)
    if names != set(files) | {"manifest.json"} or manifest != _manifest(files):
        raise ValueError()
    return {"count": len(files) - 1, "manifest_sha256": checksum}


def main(argv=None):
    parser = argparse.ArgumentParser(description="本机项目档案导出与校验")
    modes = parser.add_subparsers(dest="mode", required=True)
    save = modes.add_parser("export")
    for key in ("home", "config", "out"):
        save.add_argument("--" + key, type=Path, required=True)
    check = modes.add_parser("verify")
    check.add_argument("folder", type=Path)
    check.add_argument("--sha256")
    args = parser.parse_args(argv)
    try:
        if args.mode == "export":
            info = export(args.home, args.config, args.out)
        else:
            info = verify(args.folder, args.sha256)
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        sqlite3.Error,
        RecursionError,
        ImportError,
    ):
        sys.exit("操作失败。请检查本机数据目录、私人授权、空闲新路径或导出完整性。")
    print(json.dumps(info))


if __name__ == "__main__":
    main()
