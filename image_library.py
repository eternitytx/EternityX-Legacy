"""Private image vault. Authorized clients only receive bounded text, never pixels."""

import runtime_config
from dataclasses import dataclass
import hashlib
import heapq
import json
from pathlib import Path
import re
import time

from fastapi import HTTPException

import agent_tools
from file_guard import local_scan
import image_features as features
from memory import new_id, stamp


REVIEW = "Studio Picture Review"
SCHEMA = """
CREATE TABLE IF NOT EXISTS pictures(
 id TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL,
 created TEXT NOT NULL, source TEXT, digest TEXT NOT NULL,
 title TEXT NOT NULL, width INTEGER NOT NULL,height INTEGER NOT NULL,
 mime TEXT NOT NULL, original BLOB, thumbnail BLOB NOT NULL, preview BLOB NOT NULL,
 feature BLOB NOT NULL, colors TEXT NOT NULL, labels TEXT NOT NULL,
 caption TEXT NOT NULL DEFAULT '',ocr TEXT NOT NULL DEFAULT '',
 embedding BLOB,encoder TEXT NOT NULL,origin TEXT NOT NULL DEFAULT 'local',
 protected INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 0,
 job TEXT,diagnostic TEXT NOT NULL DEFAULT '',version INTEGER NOT NULL DEFAULT 1,
 model TEXT NOT NULL DEFAULT '', usage TEXT,
 CHECK((source IS NULL) = (original IS NOT NULL)),
 CHECK(enabled=0 OR (protected=0 AND source IS NULL AND job IS NULL)),
 UNIQUE(project,owner,source));
CREATE UNIQUE INDEX IF NOT EXISTS picture_one_upload ON pictures(project,owner,digest) WHERE source IS NULL;
CREATE INDEX IF NOT EXISTS picture_list ON pictures(project,owner,created DESC);
CREATE TABLE IF NOT EXISTS picture_calls(
 job TEXT PRIMARY KEY,kind TEXT NOT NULL CHECK(kind IN ('index','question')));
CREATE TRIGGER IF NOT EXISTS picture_remove_access AFTER DELETE ON members BEGIN
 UPDATE pictures SET enabled=0, job=NULL, version=version+1
 WHERE project=OLD.project AND owner=OLD.user;
END;
CREATE TRIGGER IF NOT EXISTS picture_forget_source AFTER DELETE ON sources BEGIN
 DELETE FROM pictures WHERE source=OLD.id AND owner=OLD.owner AND project=OLD.project;
END;
"""

CARD = """id,title,width,height,created,source,caption,ocr,labels,diagnostic,origin,enabled,
protected,job,version,model,usage"""
# Authorize the existing historical source too. No cross-owner or shared fallback.
VISIBLE = """project=? AND owner=? AND (source IS NULL OR EXISTS
 (SELECT 1 FROM sources s WHERE s.id=pictures.source AND s.project=pictures.project
 AND s.owner=pictures.owner AND s.source_hash=pictures.digest
 AND s.scope='private' AND s.lane='asset'))"""


def _review_scope(store, actor):
    """Only a short-lived, locally issued operator session can enter the migration inbox."""
    from local_keys import identity
    from vault import read_private

    root = runtime_config.root()
    if (
        store.root.absolute() != root / "data"
        or actor.get("network")
        or (actor["user"], actor["project"]) != identity(root)
    ):
        raise PermissionError("待核图片仅供已配对的本机操作员查看。")
    policy = json.loads(read_private(root / "config" / "ov-policy.json"))
    owner, project = policy["spaces"]["review"]
    return project, owner


@dataclass(frozen=True)
class Scope:
    who: tuple
    client: bool = False
    review: bool = False

    @property
    def where(self):
        if self.client:
            return VISIBLE + " AND source IS NULL AND protected=0 AND enabled=1 AND job IS NULL"
        if self.review:
            return VISIBLE + " AND source IS NOT NULL"
        return VISIBLE


def scope(store, db, actor, *, client=False):
    user, project = actor["user"], actor["project"]
    auth = db.execute(
        """SELECT c.* FROM clients c JOIN members m ON m.user=c.user AND m.project=c.project
           WHERE c.id=? AND c.user=? AND c.project=? AND c.private=1
           AND (c.expires=0 OR c.expires>?)""",
        (actor["id"], user, project, time.time()),
    ).fetchone()
    if (
        not auth
        or not actor["private"]
        or actor["access"] != auth["access"]
        or auth["access"] not in (("read", "write") if client else ("studio",))
    ):
        raise PermissionError("需要当前空间有效的私人凭证。")
    if (
        actor.get("network")
        and not db.execute(
            "SELECT 1 FROM network_grants WHERE client_id=?", (actor["id"],)
        ).fetchone()
    ):
        raise PermissionError("网络访问已撤销。")
    if not client and auth["client"] == REVIEW:
        who = _review_scope(store, actor)
        if not db.execute(
            "SELECT 1 FROM members WHERE project=? AND user=? AND role='owner'", who
        ).fetchone():
            raise PermissionError("待核空间不可用。")
        return Scope(who, review=True)
    return Scope((project, user), client=client)


def fetch(db, area, uid, version=None, *, fields=CARD):
    row = db.execute(
        f"SELECT {fields} FROM pictures WHERE {area.where} AND id=?", (*area.who, uid)
    ).fetchone()
    if not row:
        raise HTTPException(404, "没有可读取的图片。")
    if version is not None and row["version"] != version:
        raise HTTPException(409, "图片已更新，请刷新后重试。")
    return row


def guarded(title, caption, ocr, labels):
    text = "\n".join([title, caption, ocr, *labels])
    return agent_tools.local_only(text) or bool(
        re.search(
            r"(?i)://|www\.|data:\s*(?:image|application)/|(?:账号|身份证|信用卡|住址|禁止分享|内网地址|隐私)",
            text,
        )
    )


def card(row, query="", score=None, matched=None, *, full=False, client=False):
    labels = json.loads(row["labels"])
    item = dict(
        id=row["id"],
        title=row["title"],
        width=row["width"],
        height=row["height"],
        labels=labels,
        matched=matched or [],
        score=score,
    )
    for key in ("caption", "ocr"):
        item[key] = row[key] if full else features.snippet(row[key], query)
    if client:
        return dict(item, target="images")
    status = (
        "pending"
        if row["job"]
        else ("partial" if row["caption"] else "failed")
        if row["diagnostic"]
        else "ready"
        if row["caption"]
        else "local"
    )
    return dict(
        item,
        created=row["created"],
        legacy=bool(row["source"]),
        enabled=bool(row["enabled"]),
        protected=bool(row["protected"]),
        status=status,
        diagnostic=row["diagnostic"],
        origin=row["origin"],
        version=row["version"],
        thumbnail=features.encode(row["thumbnail"]),
        model=row["model"],
        usage=json.loads(row["usage"]) if row["usage"] else None,
    )


def one(db, area, uid, *, full=False):
    row = fetch(
        db, area, uid, fields=CARD + ",thumbnail,mime" + (",original,digest" if full else "")
    )
    result = {"item": card(row, full=full)}
    if full:
        raw = row["original"]
        if row["source"]:
            blob = db.execute(
                "SELECT data FROM source_blobs WHERE id=?", (row["source"],)
            ).fetchone()
            raw = blob[0] if blob else None
        if not raw or hashlib.sha256(raw).hexdigest() != row["digest"]:
            raise HTTPException(409, "图片完整性检查未通过。")
        result.update(image=features.encode(raw), mime=row["mime"])
    return result


def prepare(store, raw, title, caption=""):
    title = features.clean(title, 100) or "未命名图片"
    data = features.extract(raw)
    labels = data.pop("labels")
    embedding, encoder = features.embed(store, title, caption, labels, "")
    return dict(
        data,
        title=title,
        digest=hashlib.sha256(raw).hexdigest(),
        labels=json.dumps(labels, ensure_ascii=False),
        original=raw,
        embedding=embedding,
        encoder=encoder,
        caption=caption,
        protected=int(guarded(title, caption, "", labels)),
    )


def insert(db, area, prepared, *, source=None, created=None):
    if source:
        check = db.execute(
            """SELECT 1 FROM sources WHERE id=? AND project=? AND owner=?
                   AND lane='asset' AND scope='private' AND source_hash=?""",
            (source, *area.who, prepared["digest"]),
        ).fetchone()
        if not check:
            raise PermissionError("来源版本或权限已更改。")
    elif area.review or area.client:
        raise PermissionError("待核视图只允许查看原有图片。")
    row = db.execute(
        "SELECT id FROM pictures WHERE "
        + area.where
        + (" AND source=?" if source else " AND source IS NULL AND digest=?"),
        (*area.who, source or prepared["digest"]),
    ).fetchone()
    if row:
        return dict(one(db, area, row[0]), duplicate=True)
    uid = new_id()
    db.execute(
        """INSERT INTO pictures(id,project,owner,created,source,digest,title,width,height,mime,
           original,thumbnail,preview,feature,colors,labels,caption,embedding,encoder,origin,protected)
           VALUES(:id,:project,:owner,:created,:source,:digest,:title,:width,:height,:mime,
           :original,:thumbnail,:preview,:feature,:labels,:labels,:caption,:embedding,:encoder,:origin,:protected)""",
        dict(
            prepared,
            id=uid,
            project=area.who[0],
            owner=area.who[1],
            created=created or stamp(),
            source=source,
            original=None if source else prepared["original"],
            origin="ov" if source and prepared["caption"] else "local",
        ),
    )
    return dict(one(db, area, uid), duplicate=False)


def browse(db, area, offset, limit):
    total = db.execute(f"SELECT count(*) FROM pictures WHERE {area.where}", area.who).fetchone()[0]
    rows = db.execute(
        f"SELECT {CARD},thumbnail FROM pictures WHERE {area.where} "
        "ORDER BY created DESC,id LIMIT ? OFFSET ?",
        (*area.who, limit, offset),
    )
    return dict(total=total, items=[card(r) for r in rows])


@local_scan()
def search(store, actor, text, limit, *, feature=None, similar_id=None, client=False):
    with store.db() as db:
        area = scope(store, db, actor, client=client)
        if similar_id:
            target = fetch(db, area, similar_id, fields="version,feature")
            feature = target["feature"]
    request = features.Query(store, text, feature)
    with store.db() as db:
        db.execute("BEGIN")
        area = scope(store, db, actor, client=client)
        if similar_id:
            fetch(db, area, similar_id, target["version"], fields="version")
        # Only copy winning thumbnails into memory. Never query outside this scope.
        rows = db.execute(
            f"SELECT {CARD},encoder,embedding,feature FROM pictures WHERE {area.where} AND id<>?",
            (*area.who, similar_id or ""),
        )
        best = []
        total = 0
        for row in rows:
            scored = request.score(row)
            if not scored:
                continue
            if client and guarded(
                row["title"], row["caption"], row["ocr"], json.loads(row["labels"])
            ):
                continue
            score, why = scored
            total += 1
            heapq.heappush(best, (score, row["created"], row["id"], why, row["version"]))
            if len(best) > limit:
                heapq.heappop(best)
    with store.db() as db:
        db.execute("BEGIN")
        area = scope(store, db, actor, client=client)
        if similar_id:
            fetch(db, area, similar_id, target["version"], fields="version")
        items = []
        for score, _, uid, why, version in sorted(best, reverse=True):
            row = fetch(db, area, uid, version, fields=CARD + ("" if client else ",thumbnail"))
            items.append(card(row, request.text, score, why, client=client))
    if client:
        return {"items": items}
    return dict(items=items, total=total)


def client_search(store, actor, query, limit=5):
    if (
        not isinstance(query, str)
        or not query.strip()
        or type(limit) is not int
        or not 1 <= limit <= 20
    ):
        raise ValueError("请核对查询文本和数量。")
    return search(store, actor, query, limit, client=True)


def edit(store, actor, uid, version, caption):
    caption = features.clean(caption, 500)
    if not caption:
        raise ValueError("请填写描述。")
    with store.db() as db:
        area = scope(store, db, actor)
        record = fetch(db, area, uid, version, fields=CARD + ",colors")
    # Manual corrections replace all inferred fields, including OCR and old labels.
    labels = json.loads(record["colors"])
    embedding, encoder = features.embed(store, record["title"], caption, labels, "")
    protected = guarded(record["title"], caption, "", labels)
    with store.db(True) as db:
        area = scope(store, db, actor)
        fetch(db, area, uid, record["version"])
        db.execute(
            """UPDATE pictures SET caption=?,ocr='',labels=colors,model='',usage=NULL,origin='manual',
                   enabled=0,job=NULL,diagnostic='',protected=max(protected,?),embedding=?,encoder=?,version=version+1
                   WHERE id=?""",
            (caption, int(protected), embedding, encoder, uid),
        )
        return one(db, area, uid)


def change(db, area, op, uid, version, enabled=None):
    row = fetch(db, area, uid, version)
    if op == "delete":
        db.execute("DELETE FROM pictures WHERE id=?", (uid,))
        return {"ok": True}
    if enabled and (
        row["job"]
        or row["source"]
        or row["protected"]
        or guarded(row["title"], row["caption"], row["ocr"], json.loads(row["labels"]))
    ):
        raise PermissionError("待核、处理中或可能含敏感内容的图片无法授权。")
    db.execute("UPDATE pictures SET enabled=?, version=version+1 WHERE id=?", (int(enabled), uid))
    return one(db, area, uid)
