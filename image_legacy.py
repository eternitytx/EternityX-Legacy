"""Build an image index from already archived private attachments. Never import an original."""

from __future__ import annotations

import runtime_config
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from contextlib import closing

import image_features as features
import image_library as library
from memory import Encoder, Store, digest
from ov_sync import Reader, enumerate_files
from vault import read_private

BAD = re.compile(
    r"(?i)(?:image summary generation failed|failed to (?:summari[sz]e|generate)|"
    r"not yet implemented|unsupported (?:image|format)|format not supported|图片摘要生成失败)"
)


def existing_caption(text):
    if not isinstance(text, str) or BAD.search(text) or len(text.strip()) < 6:
        return ""
    try:
        return features.clean(text, 4000)
    except ValueError:
        return ""


def scope(home):
    policy = json.loads(read_private(home / "Recall/config/ov-policy.json"))
    owner, project = policy["spaces"]["review"]
    if not owner or not project:
        raise PermissionError("未配置独立的待核空间。")
    return library.Scope((project, owner), review=True)


def candidates(db, area):
    if (
        not area.review
        or not db.execute(
            "SELECT 1 FROM members WHERE project=? AND user=? AND role='owner'", area.who
        ).fetchone()
    ):
        raise PermissionError("待核空间不可用。")
    return db.execute(
        """SELECT s.id,s.key_id,s.source_hash,s.title,s.modified,b.mime,length(b.data) size
           FROM sources s JOIN source_blobs b ON b.id=s.id
           WHERE s.project=? AND s.owner=? AND s.scope='private' AND s.lane='asset'
           AND b.mime IN ('image/jpeg','image/png') ORDER BY s.id""",
        area.who,
    ).fetchall()


def captions(home, rows):
    """Read only verified pre-existing OV text. The search query is constant, never a photo."""
    if not rows:
        return {}
    config = home / ".openviking"
    if json.loads((config / "ov.conf").read_text())["embedding"]["dense"]["provider"] != "local":
        raise PermissionError("仅允许 OpenViking 本机文本检索。")
    root = config / "data/viking/default"
    keys = {r["key_id"] for r in rows}
    paths = {
        digest(name): name
        for name, _ in enumerate_files(root)
        if name.lower().endswith((".jpg", ".jpeg", ".png")) and digest(name) in keys
    }
    reader = Reader(root, config / "ovcli.conf")
    try:
        abstracts = {}
        for parent in sorted({str(Path(name).parent) for name in paths.values()}):
            resp = reader.client.post(
                "/api/v1/search/find",
                json={
                    "query": "图片 截图 照片",
                    "target_uri": "viking://" + parent,
                    "limit": 25,
                    "level": [2],
                },
            )
            resp.raise_for_status()
            items = resp.json().get("result") or {}
            for group in ("resources", "memories", "skills"):
                for item in items.get(group) or []:
                    text = existing_caption(item.get("abstract"))
                    if text:
                        abstracts[item.get("uri")] = text
        result = {}
        for row in rows:
            name = paths.get(row["key_id"])
            text = abstracts.get("viking://" + name) if name else None
            if not text:
                continue
            mime, raw = reader.read(name)
            if mime == row["mime"] and hashlib.sha256(raw).hexdigest() == row["source_hash"]:
                result[row["id"]] = text
        return result
    finally:
        reader.close()


def build(store, area, descriptions):
    """One atomic insertion. Re-running leaves manual corrections and permissions intact."""
    prepared = []
    with store.db() as db:
        db.execute("BEGIN")
        rows = candidates(db, area)
        for row in rows:
            if db.execute(
                "SELECT 1 FROM pictures WHERE project=? AND owner=? AND source=?",
                (*area.who, row["id"]),
            ).fetchone():
                continue
            if not 0 < row["size"] <= features.MAX_LEGACY:
                raise ValueError("附件超过本地解析上限。")
            raw = db.execute("SELECT data FROM source_blobs WHERE id=?", (row["id"],)).fetchone()[0]
            if (
                hashlib.sha256(raw).hexdigest() != row["source_hash"]
                or features.mime(raw) != row["mime"]
            ):
                raise ValueError("旧附件校验未通过。")
            title = row["title"]
            try:
                features.clean(title, 100)
            except ValueError:
                title = "历史图片"
            item = library.prepare(store, raw, title, existing_caption(descriptions.get(row["id"])))
            prepared.append((row, item))
    created = 0
    inherited = 0
    with store.db(True) as db:
        if candidates(db, area) != rows:
            raise PermissionError("旧附件数据或权限已更新。")
        for row, item in prepared:
            result = library.insert(db, area, item, source=row["id"], created=row["modified"])
            if not result["duplicate"]:
                created += 1
                inherited += int(bool(item["caption"]))
    return dict(archived=len(rows), indexed=created, inherited=inherited)


def migrate(path, home, *, apply=False, include_text=True):
    area = scope(home)
    file = path.resolve() / "recall.sqlite"
    with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = candidates(db, area)
    descriptions = captions(home, rows) if include_text else {}
    if not apply:
        return dict(archived=len(rows), verified_captions=len(descriptions), applied=False)
    encoder = Encoder(home / "models/bge-small-zh-v1.5-f16.gguf")
    return build(Store(path, encoder), area, descriptions)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data", type=Path, required=True, help="Offline copy of the Recall data directory"
    )
    parser.add_argument("--apply", action="store_true", help="Index this offline copy")
    parser.add_argument("--without-ov", action="store_true", help="Use no OpenViking service")
    options = parser.parse_args()
    if options.apply and options.data.resolve() == (runtime_config.root() / "data").resolve():
        parser.error("请先在离线副本上验收。")
    try:
        print(
            json.dumps(
                migrate(
                    options.data,
                    runtime_config.profile(),
                    apply=options.apply,
                    include_text=not options.without_ov,
                )
            )
        )
    except Exception as exc:
        raise SystemExit("旧附件索引已中止，未公开原件和诊断内容。" + type(exc).__name__) from None
