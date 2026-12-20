"""Read-only historical documents. No implicit context and no cross-project fallback."""

import runtime_config
import json
import re
from pathlib import Path
from ranking import terms
import library_topics


SCHEMA = """
CREATE TABLE IF NOT EXISTS sources(
 id TEXT PRIMARY KEY, key_id TEXT NOT NULL, source_hash TEXT NOT NULL,
 uri TEXT NOT NULL, hosts TEXT NOT NULL, source_date TEXT NOT NULL, modified TEXT NOT NULL,
 project TEXT NOT NULL, owner TEXT NOT NULL, scope TEXT NOT NULL, category TEXT NOT NULL,
 lane TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
 note_id TEXT NOT NULL, canonical TEXT NOT NULL, flags TEXT NOT NULL, imported TEXT NOT NULL,
 UNIQUE(key_id,source_hash));
CREATE INDEX IF NOT EXISTS lib_access ON sources(project,owner,lane,scope,source_date);
CREATE INDEX IF NOT EXISTS lib_notes ON sources(note_id);
CREATE TABLE IF NOT EXISTS source_blobs(id TEXT PRIMARY KEY, mime TEXT NOT NULL, data BLOB NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS source_words USING fts5(id UNINDEXED, words);
"""
LANES = ("library", "review", "prior", "asset", "pointer", "duplicate", "memory")
FIELDS = "id,title,category,lane,source_date,modified,scope"


def initialize(db):
    db.executescript(SCHEMA)


def index(db, record):
    if record["lane"] in ("memory", "duplicate"):
        return
    text = record["title"] + " " + record["body"]
    db.execute("INSERT INTO source_words VALUES (?,?)", (record["id"], " ".join(sorted(terms(text)))))


def eligibility(c, admin=False):
    if admin and c["access"] != "studio":
        raise PermissionError("仅限本人管理界面")
    if admin:
        return (
            "project=? AND (owner=? OR (scope='shared' AND lane='library')) AND lane NOT IN ('memory','duplicate')",
            (c["project"], c["user"]),
        )
    if c["access"] not in ("read", "write", "studio"):
        raise PermissionError("需要授权")
    return "project=? AND (scope='shared' OR (owner=? AND ?=1)) AND lane='library'", (
        c["project"],
        c["user"],
        int(c["private"]),
    )


def counts(db, c):
    sql, args = eligibility(c, True)
    return {
        r[0]: r[1]
        for r in db.execute(
            "SELECT category,COUNT(*) FROM sources WHERE "
            + sql
            + " GROUP BY category ORDER BY COUNT(*) DESC,category",
            args,
        )
    }


def search(
    store, c, query="", limit=10, category="", page=0, admin=False, sealed=False,
    *, topic="", subtopic="", month="", day="", lane="",
):
    from memory import secret

    query = query.strip()
    if (not query and not admin) or len(query) > 2000 or secret(query):
        raise ValueError("关键词为空、过长或含疑似密钥")
    if not 1 <= limit <= 25 or not 0 <= page <= 10000:
        raise ValueError("请核对分页参数")
    sql, args = eligibility(c, admin)
    if not admin and any((topic, subtopic, month, day, lane)):
        raise PermissionError("仅限管理界面浏览目录")
    if subtopic and not topic or day and (not month or month != day[:7]):
        raise ValueError("请核对上级主题和月份")
    if sealed:
        if not admin:
            raise PermissionError("仅限管理界面查看全部密钥引用")
        sql += " AND (instr(body,'recall-key://') OR instr(title,'recall-key://'))"
    if category:
        sql += " AND category=?"
        args += (category,)
    order = "source_date DESC,modified DESC,id"
    sort_values = ()
    if query:
        # Require all query tokens for nonliteral results. Never return restricted metadata.
        lexical = " AND ".join('"' + t + '"' for t in sorted(terms(query))[:50])
        sql += " AND (instr(lower(title),lower(?)) OR instr(lower(body),lower(?))"
        args += (query, query)
        if lexical:
            sql += " OR id IN (SELECT id FROM source_words WHERE source_words MATCH ?)"
            args += (lexical,)
        sql += ")"
        order = "(instr(lower(title),lower(?))>0) DESC,(instr(lower(body),lower(?))>0) DESC," + order
        sort_values = (query, query)
    with store.db() as db:
        db.execute("BEGIN")
        if admin:
            # Order the whole authorized set before grouping and paging. Fetch
            # bodies only for this page, in the same SQLite snapshot.
            metadata = db.execute(
                f"SELECT id,title,category,source_date,lane FROM sources WHERE {sql} ORDER BY {order}",
                (*args, *sort_values),
            )
            total, paths, facets = library_topics.browse(
                metadata, topic, subtopic, month, day, lane, page * limit, limit
            )
            by_id = {}
            if paths:
                marks = ",".join("?" for _ in paths)
                by_id = {r["id"]: r for r in db.execute(
                    f"SELECT {FIELDS},body FROM sources WHERE id IN ({marks})", tuple(paths)
                )}
            records = (by_id[uid] for uid in paths)
        else:
            total = db.execute("SELECT count(*) FROM sources WHERE " + sql, args).fetchone()[0]
            records = db.execute(
                f"SELECT {FIELDS},body FROM sources WHERE {sql} ORDER BY {order} LIMIT ? OFFSET ?",
                (*args, *sort_values, limit, limit * page),
            )
        items = []
        for row in records:
            r = dict(row)
            if admin:
                r["topic"], r["subtopic"] = paths[r["id"]]
            text = r.pop("body")
            pos = max(0, text.lower().find(query.lower()) - 70) if query else 0
            r["excerpt"] = (
                ("…" if pos else "") + text[pos : pos + 255] + ("…" if pos + 255 < len(text) else "")
            )
            r["has_reference"] = "recall-key://" in text or "recall-key://" in r["title"]
            r["target"] = "library"
            items.append(r)
        result = {"items": items, "page": page, "total": total, "limit": limit}
        if admin:
            result["facets"] = facets
        return result


def describe(row, admin):
    result = dict(row)
    if admin:
        result["topic"], result["subtopic"] = library_topics.classify(result["category"], result["title"])
        result["flags"] = json.loads(result["flags"])
        result["hosts"] = json.loads(result["hosts"])
        if "body" in result:
            ids = sorted(
                set(
                    re.findall(
                        r"recall-key://([a-f0-9]{32})(?![a-zA-Z0-9])",
                        result["title"] + "\n" + result["body"],
                    )
                )
            )
            held = "凭据归属待核，禁止调用" in result["flags"]
            result["references"] = [
                {
                    "ref": "recall-key://" + uid,
                    "file": str(runtime_config.root() / "vault" / (uid + ".recallkey")),
                    "locked": held,
                }
                for uid in ids
            ]
    result["target"] = "library"
    return result


def read(store, c, uid, admin=False):
    sql, args = eligibility(c, admin)
    fields = FIELDS + ",body"
    if admin:
        fields += ",uri,hosts,flags"
    with store.db() as db:
        r = db.execute(
            "SELECT " + fields + " FROM sources WHERE id=? AND " + sql, (uid, *args)
        ).fetchone()
        if not r:
            raise LookupError("无权读取此资料")
        return describe(r, admin)


def asset(store, c, uid):
    sql, args = eligibility(c, True)
    with store.db() as db:
        row = db.execute(
            "SELECT mime,data FROM source_blobs WHERE id=? AND id IN (SELECT id FROM sources WHERE lane='asset' AND "
            + sql
            + ")",
            (uid, *args),
        ).fetchone()
        if not row or row["mime"] not in ("image/png", "image/jpeg"):
            raise LookupError("无权读取此附件")
        return row[0], bytes(row[1])


def provenance(store, c, uid):
    if c["access"] != "studio":
        raise PermissionError("仅作者可查看来源")
    with store.db() as db:
        rows = db.execute(
            "SELECT "
            + FIELDS
            + ",flags,hosts,uri FROM sources WHERE owner=? AND project=? AND note_id=? "
            "AND EXISTS(SELECT 1 FROM notes WHERE id=? AND owner=? AND project=?) ORDER BY modified DESC",
            (c["user"], c["project"], uid, uid, c["user"], c["project"]),
        )
        return [describe(r, True) for r in rows]
