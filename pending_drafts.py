"""Explicit Codex review reads. No promotion, recall indexes, traces or model calls."""

import hashlib
import hmac
import json
import unicodedata

from adapters.recall import drafts
from file_guard import known, local_scan
from ranking import require_reader
from review import normalized


def allowed(db, actor):
    """Use the live paired credential, never a display name, project argument or device label."""
    if (not actor.get("id") or not actor.get("hash") or not actor.get("private")
            or actor.get("access") != "write"):
        return False
    require_reader(db, actor)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='learn_installations'").fetchone():
        return False
    return bool(db.execute("""
        SELECT 1 FROM clients c
        JOIN learn_clients g ON g.client=c.id AND g.owner=c.user AND g.project=c.project
        JOIN learn_installations i ON i.client=c.id AND i.owner=c.user AND i.project=c.project
        WHERE c.id=? AND c.hash=? AND c.user=? AND c.project=?
          AND g.channel='codex' AND g.enabled=1 AND i.paused=0 AND length(i.verifier)=64
    """, (actor["id"], actor["hash"], actor["user"], actor["project"])).fetchone())


def _authorize(db, actor):
    db.execute("BEGIN")
    if not allowed(db, actor):
        raise PermissionError("仅限本人当前空间已配对的 Codex。")


def _rows(db, actor, uid=None):
    _authorize(db, actor)
    sql = """SELECT id,title,body,kind,status,scope,revision,created,updated FROM notes
             WHERE project=? AND owner=? AND status='draft' AND scope='private'"""
    args = (actor["project"], actor["user"])
    if uid:
        return db.execute(sql + " AND id=?", (*args, uid))
    return db.execute(sql + " ORDER BY created DESC, rowid DESC", args)


def _text(value):
    if known(value) or not drafts.safe(value):
        return "〔含敏感内容，请在 Studio 核对〕"
    return value


def _project(row):
    return dict(row, title=_text(row["title"]), body=_text(row["body"]))


def read(store, actor, uid):
    drafts.identifier(uid)
    with store.db() as db, local_scan():
        row = _rows(db, actor, uid).fetchone()
        if not row:
            raise LookupError("draft_not_found")
        return dict(_project(row), target="drafts", notice=drafts.NOTICE)


def _protected(text):
    normal = unicodedata.normalize("NFKC", text)
    return not drafts.safe(text) or known(text) or (normal != text and known(normal))


def status(store, actor, uid):
    """A receipt for an owned private submission, never an archived content reader."""
    import astra_decisions

    drafts.identifier(uid)
    who = actor["project"], actor["user"]
    with store.db() as db, local_scan():
        _authorize(db, actor)
        row = db.execute("""
            SELECT n.status,n.revision FROM notes n
            WHERE n.project=? AND n.owner=? AND n.id=? AND n.scope='private'
              AND (n.status='draft' OR EXISTS(
                SELECT 1 FROM memory_events e WHERE e.note=n.id AND e.project=n.project
                AND e.owner=n.owner AND e.scope='private' AND e.status='draft'))
        """, (*who, uid)).fetchone()
        if not row:
            raise LookupError("draft_not_found")
        info = astra_decisions.review_status(db, who, uid)
        if info is None:
            state = "pending" if row["status"] == "draft" else row["status"]
            info = dict(state=state, outcome="", reason="", model="", related_id="", retryable=False)
        # An old link cannot carry permission to read the target. Recheck both
        # ends in this snapshot, even if the decision was already authorized.
        related = info["related_id"]
        if related:
            target = db.execute("""
                SELECT title,body FROM notes WHERE project=? AND owner=? AND id=?
                  AND scope='private' AND status='active'
            """, (*who, related)).fetchone()
            if not target or related == uid or any(_protected(value) for value in (*target, related)):
                info = dict(info, related_id="")
        result = dict(info, id=uid, target="draft_status", revision=row["revision"])
        try:
            drafts.check_status(result, uid)
        except drafts.DraftError:
            raise PermissionError("审核回执不可用") from None
        if any(_protected(value) for value in result.values() if isinstance(value, str)):
            raise PermissionError("审核回执不可用")
        return result


def _excerpt(body, words):
    if len(body) <= 200:
        return body
    folded = normalized(body)
    offset = min((folded.index(word) for word in words if word in folded), default=0)
    start = max(0, min(len(body) - 200, offset - 60))
    return ("…" if start else "") + body[start:start+200] + ("…" if start+200 < len(body) else "")


def search(store, actor, query, limit=5, cursor=""):
    drafts.payload(query, limit, cursor=cursor)
    words = normalized(query).split()
    offset = int(cursor.split(".")[0]) if cursor else 0
    items, total = [], 0
    with store.db() as db, local_scan():
        records = _rows(db, actor)
        if known(query):
            raise ValueError("invalid_draft_search")
        # Bind the page position to this authority, selector and ordered revisions.
        # A concurrent approval, edit or withdrawal must not silently skip another draft.
        snapshot = hmac.new(actor["hash"].encode(), digestmod=hashlib.sha256)
        snapshot.update(json.dumps([actor["id"], actor["project"], actor["user"], words]).encode())
        for row in records:
            if words:
                item = _project(row)
                text = normalized(item["title"] + " " + item["body"])
                if not all(word in text for word in words):
                    continue
            snapshot.update(f'/{row["id"]}:{row["revision"]}'.encode())
            if offset <= total < offset + limit:
                if not words:
                    item = _project(row)
                item["excerpt"] = _excerpt(item.pop("body"), words)
                items.append(item)
            total += 1

        def position(start):
            digest = snapshot.copy()
            digest.update(f"/offset:{start}".encode())
            return f"{start}.{digest.hexdigest()[:24]}"

        if cursor and (offset >= total or not hmac.compare_digest(cursor, position(offset))):
            raise drafts.DraftError("drafts_changed_restart_search")
        end = offset + len(items)
        return dict(target="drafts", notice=drafts.NOTICE, total=total, items=items,
                    next_cursor=position(end) if end < total else None)
