"""Revision references for local maintenance. The Store owns the transaction.

No conversation, note text, client label, token or grant is copied into this log.
An event is evidence of a change, never authority to read or send the change.
"""

from datetime import datetime
import json
import re
import time
import uuid


SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_events(
    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
    project TEXT NOT NULL, owner TEXT NOT NULL,
    note TEXT NOT NULL, revision INTEGER NOT NULL, previous_revision INTEGER NOT NULL,
    action TEXT NOT NULL, scope TEXT NOT NULL, status TEXT NOT NULL,
    source TEXT NOT NULL, client TEXT NOT NULL, source_event TEXT NOT NULL,
    occurred INTEGER NOT NULL, received INTEGER NOT NULL, batch TEXT NOT NULL,
    UNIQUE(note,revision)
);
CREATE INDEX IF NOT EXISTS memory_stream ON memory_events(project,owner,seq);
CREATE INDEX IF NOT EXISTS memory_recent ON memory_events(project,owner,seq)
    WHERE action<>'historical';
CREATE INDEX IF NOT EXISTS memory_history ON notes(project,owner,id);

CREATE TABLE IF NOT EXISTS memory_cursors(
    project TEXT NOT NULL, owner TEXT NOT NULL, generation INTEGER NOT NULL,
    stream INTEGER NOT NULL DEFAULT 0, history_after TEXT NOT NULL DEFAULT '',
    history_done INTEGER NOT NULL DEFAULT 0, scanned INTEGER NOT NULL DEFAULT 0,
    suspended INTEGER NOT NULL DEFAULT 0, replays INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(project,owner)
);
CREATE TABLE IF NOT EXISTS memory_work(
    work TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL,
    event TEXT NOT NULL, generation INTEGER NOT NULL, cause TEXT NOT NULL,
    state TEXT NOT NULL, reason TEXT NOT NULL, due INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, UNIQUE(event,generation)
);
CREATE INDEX IF NOT EXISTS memory_ready ON memory_work(project,owner,generation,state,due);

CREATE INDEX IF NOT EXISTS memory_claim_ready ON memory_work(project,owner,generation,due)
    WHERE state IN ('queued','retry');
CREATE INDEX IF NOT EXISTS memory_review_ready ON memory_work(project,owner,generation,due)
    WHERE cause='review' AND state IN ('queued','retry');
CREATE TRIGGER IF NOT EXISTS memory_superseded AFTER INSERT ON memory_events
WHEN NEW.revision>1 BEGIN
    UPDATE memory_work SET state='stale',reason='superseded',due=0
      WHERE event IN (SELECT id FROM memory_events WHERE note=NEW.note AND revision<NEW.revision)
        AND state IN ('queued','running','retry','done');
END;
CREATE TRIGGER IF NOT EXISTS memory_departure AFTER DELETE ON members BEGIN
    DELETE FROM memory_work WHERE project=OLD.project AND owner=OLD.user;
    DELETE FROM memory_cursors WHERE project=OLD.project AND owner=OLD.user;
END;
CREATE TABLE IF NOT EXISTS memory_revoked(client TEXT PRIMARY KEY);
CREATE TRIGGER IF NOT EXISTS memory_network_off AFTER DELETE ON network_grants
WHEN EXISTS (SELECT 1 FROM clients WHERE id=OLD.client_id) BEGIN
    INSERT OR IGNORE INTO memory_revoked VALUES(OLD.client_id);
END;
CREATE TRIGGER IF NOT EXISTS memory_client_off AFTER DELETE ON clients BEGIN
    DELETE FROM memory_revoked WHERE client=OLD.id;
END;
"""


# Install after the optional pairing tables. Event sequences are committed in
# the same SQLite write order as grant changes, unlike second-granularity times.
LEARNING_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_learning_fence(
    client TEXT PRIMARY KEY NOT NULL, max_seq INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS memory_learning_client ON memory_events(client,seq)
    WHERE source='learning';
"""
for _table, _change in (
    ("learn_installations", "NEW.paused<>0 OR NEW.verifier IS NOT OLD.verifier"),
    ("learn_clients", "NEW.enabled<>1 OR NEW.device IS NOT OLD.device OR NEW.channel IS NOT OLD.channel"),
    ("learn_settings", "NEW.enabled<>1"),
):
    if _table == "learn_settings":
        _scope = "project=OLD.project AND owner=OLD.owner"
    else:
        _scope = "client=OLD.client"
        _change += " OR NEW.client IS NOT OLD.client"
    _change += " OR NEW.project IS NOT OLD.project OR NEW.owner IS NOT OLD.owner"
    for _action, _when in (("UPDATE", _change), ("DELETE", "1")):
        LEARNING_SCHEMA += f"""
        CREATE TRIGGER IF NOT EXISTS memory_fence_{_table}_{_action} AFTER {_action} ON {_table}
        WHEN {_when} BEGIN
            INSERT INTO memory_learning_fence(client,max_seq)
                SELECT client,max(seq) FROM memory_events
                WHERE {_scope} AND source='learning' AND client<>'' GROUP BY client
                ON CONFLICT(client) DO UPDATE SET max_seq=max(max_seq,excluded.max_seq);
        END;
        """

_REFERENCE = re.compile(r"[0-9a-f]{32}(?:[0-9a-f]{32})?")
_REASONS = frozenset((
    "restricted", "classified", "due_checked", "duplicate", "conflict", "related",
    "brief_override", "no_grant", "model_queued", "already_checked", "input_limit",
    "local_hint", "content_guard", "provider_scope", "neighbor_scope", "kept_local", "origin_unverified",
    "local_error", "cancelled", "stale", "superseded", "interrupted", "policy",
    "done", "ignored", "failed", "unknown", "retry",
))
_ACTIONS = frozenset((
    "create", "edit", "confirm", "archive", "restore", "undo", "restore_version", "share",
    "unshare", "draft", "add", "update", "merge", "retire", "approve", "reject", "revoke",
))


def _reference(value):
    return value if isinstance(value, str) and _REFERENCE.fullmatch(value) else ""


def _time(value):
    try:
        return int(datetime.fromisoformat(value).timestamp())
    except (TypeError, ValueError, OverflowError, OSError):
        return 0  # Unknown legacy time. Do not pretend a backfill happened today.


def _member(db, who):
    return db.execute("SELECT 1 FROM members WHERE project=? AND user=?", who).fetchone() is not None


def _has(db, table):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _action(db, note):
    if note["revision"] == 1:
        return "create"
    prev = db.execute(
        "SELECT record FROM revisions WHERE note=? AND revision=?",
        (note["id"], note["revision"] - 1),
    ).fetchone()
    if not prev:
        return "edit"
    before = json.loads(prev[0])
    if before["status"] != note["status"]:
        if note["status"] == "archived":
            return "archive"
        if before["status"] == "archived":
            return "restore"
        return "confirm" if note["status"] == "active" else "draft"
    if before["scope"] != note["scope"]:
        return "share" if note["scope"] == "shared" else "unshare"
    return "edit"


def _origin(db, who, actor, note):
    when = _time(note["updated"])
    batch = _reference(actor.get("batch"))
    if "learning_client" in actor or "learning_event" in actor:
        # These are server-supplied references, not the Studio-equivalent executor.
        client = _reference(actor.get("learning_client"))
        event = _reference(actor.get("learning_event"))
        if not client or not event:
            raise ValueError("学习来源引用不完整")
        if _has(db, "learn_events"):
            row = db.execute(
                "SELECT project,owner,client,occurred,received,event FROM learn_events WHERE id=?",
                (event,),
            ).fetchone()
            if row:
                if tuple(row[:3]) != (*who, client):
                    raise PermissionError("学习来源与记忆身份不一致")
                return "learning", client, event, row[3], row[4], batch or _reference(row[5])
        # An explicitly restored version may record its learning receipt after the note.
        occurred = actor.get("learning_occurred", when)
        received = actor.get("learning_received", when)
        return "learning", client, event, int(occurred), int(received), batch
    client = _reference(actor.get("id"))
    if client and actor["access"] in ("write", "studio"):
        source = "writer" if actor["access"] == "write" else "studio"
        event = _reference(note["idem"]) if note["revision"] == 1 else ""
        return source, client, event, when, when, batch
    return "system", "", "", when, when, batch


def _append(db, note, action, origin):
    uid = uuid.uuid4().hex
    db.execute(
        """INSERT INTO memory_events(id,project,owner,note,revision,previous_revision,
                   action,scope,status,source,client,source_event,occurred,received,batch)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(note,revision) DO NOTHING""",
        (uid, note["project"], note["owner"], note["id"], note["revision"],
         note["revision"] - 1, action, note["scope"], note["status"], *origin),
    )


def emit(db, actor, note, *, action=None):
    """Append once after _write_revision, before the caller commits either record."""
    who = note["project"], note["owner"]
    if not db.in_transaction:
        raise RuntimeError("变更事件须与记忆修订在同一事务内提交")
    if (actor["project"], actor["user"]) != who:
        raise PermissionError("变更来源与记忆身份不一致")
    if not db.execute(
        """SELECT 1 FROM notes n JOIN revisions r ON r.note=n.id AND r.revision=n.revision
           WHERE n.project=? AND n.owner=? AND n.id=? AND n.revision=? AND n.scope=? AND n.status=?""",
        (*who, note["id"], note["revision"], note["scope"], note["status"]),
    ).fetchone():
        raise ValueError("找不到对应的当前记忆修订")
    action = action or actor.get("learning_action") or _action(db, note)
    if action not in _ACTIONS:
        raise ValueError("未知记忆变更类型")
    _append(db, note, action, _origin(db, who, actor, note))
    return lookup(db, who, note["id"], note["revision"])


def lookup(db, who, note_id, revision):
    """Historical reference only. Use read() for current local work."""
    row = db.execute(
        """SELECT e.* FROM memory_events e JOIN members m
           ON m.project=e.project AND m.user=e.owner
           WHERE e.project=? AND e.owner=? AND e.note=? AND e.revision=?""",
        (*who, note_id, revision),
    ).fetchone()
    return dict(row) if row else None


def _live(db, who, event, fields):
    if not event or (event.get("project"), event.get("owner")) != who:
        return None
    # Compare the persisted event sequence, never a caller-provided cursor.
    # Filtering here also blocks queued work and reads after a same-second re-pair.
    fence = ""
    if event["source"] == "learning" and _has(db, "memory_learning_fence"):
        fence = """ AND NOT EXISTS (SELECT 1 FROM memory_learning_fence f
                                    WHERE f.client=e.client AND e.seq<=f.max_seq)"""
    return db.execute(
        "SELECT " + fields + """ FROM memory_events e
           JOIN members m ON m.project=e.project AND m.user=e.owner
           JOIN notes n ON n.id=e.note AND n.revision=e.revision
             AND n.project=e.project AND n.owner=e.owner
           WHERE e.project=? AND e.owner=? AND e.id=? AND e.note=? AND e.revision=?
             AND e.source=? AND e.client=? AND e.source_event=?
             AND n.status='active' AND n.scope='private'
             AND e.status=n.status AND e.scope=n.scope""" + fence,
        (*who, event["id"], event["note"], event["revision"],
         event["source"], event["client"], event["source_event"]),
    ).fetchone()


def current(db, who, event):
    """Verify a current private revision, independent of any job or cloud grant."""
    return _live(db, who, event, "1") is not None


def read(db, who, event):
    """Fetch the current private note under the same query that revalidates it."""
    row = _live(db, who, event, "n.*")
    return dict(row) if row else None


def source_live(db, who, event):
    """Verify the origin, never the policy for a cloud request. Fail closed on gaps."""
    if (not current(db, who, event) or event["source"] not in ("writer", "learning")
            or not event["client"]):
        return False
    client = event["client"]
    if not db.execute(
        """SELECT 1 FROM clients c WHERE c.project=? AND c.user=? AND c.id=?
           AND c.access='write' AND c.private=1 AND (c.expires=0 OR c.expires>?)
           AND NOT EXISTS(SELECT 1 FROM memory_revoked WHERE client=c.id)""",
        (*who, client, time.time()),
    ).fetchone():
        return False
    if event["source"] == "writer":
        return True
    required = ("learn_events", "learn_history", "learn_settings", "learn_clients", "learn_installations")
    if not all(_has(db, name) for name in required):
        return False
    return db.execute(
        """SELECT 1 FROM learn_events e
           JOIN learn_history h ON h.event=e.id AND h.note=e.note
             AND h.project=e.project AND h.owner=e.owner
           JOIN learn_clients c ON c.client=e.client AND c.project=e.project AND c.owner=e.owner
             AND c.channel=e.channel AND c.device=e.device AND c.enabled=1
           JOIN learn_settings s ON s.project=e.project AND s.owner=e.owner AND s.enabled=1
           WHERE e.project=? AND e.owner=? AND e.client=? AND e.id=? AND e.note=?
             AND h.revision=? AND e.revision=h.revision AND e.occurred>=max(c.since,s.since)
             AND e.channel IN ('codex','hermes') AND e.origin='user'
             AND NOT EXISTS (SELECT 1 FROM learn_installations i
               WHERE i.client=e.client AND (i.paused<>0 OR i.project<>e.project OR i.owner<>e.owner))""",
        (*who, client, event["source_event"], event["note"], event["revision"]),
    ).fetchone() is not None


def _limit(limit):
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("批次大小须为 1 至 500")
    return limit


def changes(db, who, after=0, *, limit=100):
    """A bounded stream including archive, scope and undo invalidations."""
    return [dict(row) for row in db.execute(
        """SELECT e.* FROM memory_events e JOIN members m ON m.project=e.project AND m.user=e.owner
           WHERE e.project=? AND e.owner=? AND e.seq>? ORDER BY e.seq LIMIT ?""",
        (*who, after, _limit(limit)),
    )]


def _backfill(db, who, note, learning):
    # Labels and timestamps do not identify a writer. Only the exact receipt can.
    when = _time(note["updated"])
    origin = ("historical", "", "", when, when, "")
    if learning:
        row = db.execute(
            """SELECT e.client,e.id,e.occurred,e.received,e.event FROM learn_history h
               JOIN learn_events e ON e.id=h.event AND e.project=h.project AND e.owner=h.owner
                 AND e.note=h.note
               WHERE h.project=? AND h.owner=? AND h.note=? AND h.revision=?""",
            (*who, note["id"], note["revision"]),
        ).fetchone()
        if row and _reference(row[0]) and _reference(row[1]):
            origin = ("learning", row[0], row[1], row[2], row[3], _reference(row[4]))
    _append(db, note, "historical", origin)
    return lookup(db, who, note["id"], note["revision"])


def _schedule(db, who, generation, event, cause, now):
    state, reason = "queued", ""
    if event["status"] != "active":
        state, reason = "ignored", event["status"]
    elif event["scope"] != "private":
        state, reason = "ignored", "shared"
    elif not current(db, who, event):
        state, reason = "stale", "superseded"
    result = db.execute(
        """INSERT INTO memory_work(work,project,owner,event,generation,cause,state,reason,due)
           VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(event,generation) DO NOTHING""",
        (uuid.uuid4().hex, *who, event["id"], generation, cause, state, reason, now),
    )
    return result.rowcount if state == "queued" else 0


def _now(now):
    return int(time.time() if now is None else now)


def _cursor(db, who):
    return db.execute(
        """SELECT c.* FROM memory_cursors c JOIN members m ON m.project=c.project AND m.user=c.owner
           WHERE c.project=? AND c.owner=?""", who,
    ).fetchone()


def _enabled(db, who, generation):
    cursor = _cursor(db, who)
    return bool(cursor and not cursor["suspended"] and cursor["generation"] == generation)


def has_work(db, who, generation, *, now=None):
    """Advisory read only. prepare/claim still recheck the cursor inside the write lock."""
    cursor = _cursor(db, who)
    if not cursor:
        return _member(db, who)
    if cursor["generation"] != generation:
        return cursor["generation"] < generation
    if cursor["suspended"]:
        return False
    if not cursor["history_done"]:
        return True
    return db.execute(
        """SELECT 1 FROM memory_events WHERE project=? AND owner=? AND seq>?
           UNION ALL SELECT 1 FROM memory_work WHERE project=? AND owner=? AND generation=?
             AND state IN ('queued','retry','done') AND due<=? AND (state<>'done' OR due>0)
           LIMIT 1""", (*who, cursor["stream"], *who, generation, _now(now)),
    ).fetchone() is not None


def prepare(db, who, generation, *, limit=50, now=None):
    """Advance bounded incremental, historical and due windows in one write transaction.

    The caller has already authorized local maintenance and supplies the policy version.
    Each independent window advances even when another one is continuously busy.
    """
    _limit(limit)
    now = _now(now)
    result = dict(scanned=0, incremental=0, review=0, queued=0, history_done=False)
    if not _member(db, who):
        return result
    cursor = _cursor(db, who)
    if cursor and (cursor["generation"] > generation
                   or cursor["generation"] == generation and cursor["suspended"]):
        return result
    if not cursor or cursor["generation"] != generation:
        if cursor:
            cancel(db, who)
        db.execute("INSERT OR REPLACE INTO memory_cursors(project,owner,generation) VALUES(?,?,?)",
                   (*who, generation))
        cursor = _cursor(db, who)

    stream = changes(db, who, cursor["stream"], limit=limit)
    caught_up = len(stream) < limit or not db.execute(
        "SELECT 1 FROM memory_events WHERE project=? AND owner=? AND seq>? LIMIT 1",
        (*who, stream[-1]["seq"]),
    ).fetchone()
    for event in stream:
        cause = "historical" if event["action"] == "historical" else "incremental"
        result["queued"] += _schedule(db, who, generation, event, cause, now)
        result["incremental"] += int(cause == "incremental")
    last = stream[-1]["seq"] if stream else cursor["stream"]

    if not caught_up:
        # Look ahead without advancing the contiguous watermark. The unique
        # (event,generation) constraint makes the later FIFO pass idempotent.
        for row in db.execute(
            """SELECT * FROM memory_events WHERE project=? AND owner=? AND seq>?
               AND action<>'historical' ORDER BY seq DESC LIMIT ?""",
            (*who, last, min(limit, 4)),
        ):
            result["queued"] += _schedule(db, who, generation, dict(row), "incremental", now)

    result["history_done"] = bool(cursor["history_done"])
    if not result["history_done"]:
        rows = db.execute(
            """SELECT id,project,owner,revision,scope,status,updated FROM notes
               WHERE project=? AND owner=? AND id>? ORDER BY id LIMIT ?""",
            (*who, cursor["history_after"], limit + 1),
        ).fetchall()
        result["history_done"] = len(rows) <= limit
        rows = rows[:limit]
        result["scanned"] = len(rows)
        learning = _has(db, "learn_history") and _has(db, "learn_events")
        for note in rows:
            event = lookup(db, who, note["id"], note["revision"]) or _backfill(db, who, note, learning)
            cause = "historical" if event["action"] == "historical" else "incremental"
            result["queued"] += _schedule(db, who, generation, event, cause, now)
            # The same write transaction already scheduled these backfilled rows.
            if caught_up:
                last = max(last, event["seq"])
        db.execute(
            """UPDATE memory_cursors SET history_after=?,history_done=?,scanned=scanned+?
               WHERE project=? AND owner=?""",
            (rows[-1]["id"] if rows else cursor["history_after"], result["history_done"], len(rows), *who),
        )

    if last > cursor["stream"]:
        db.execute("UPDATE memory_cursors SET stream=? WHERE project=? AND owner=?", (last, *who))
    result["review"] = db.execute(
        """UPDATE memory_work SET state='queued',cause='review',reason=''
           WHERE rowid IN (SELECT rowid FROM memory_work WHERE project=? AND owner=? AND generation=?
             AND state='done' AND due>0 AND due<=? ORDER BY due,rowid LIMIT ?)""",
        (*who, generation, now, limit),
    ).rowcount
    result["queued"] += result["review"]
    return result


def claim(db, who, generation, *, limit=10, now=None):
    """Claim local work only. Cloud dispatch and reconciliation use their own ledger."""
    if not _enabled(db, who, generation):
        return []
    now, limit = _now(now), _limit(limit)
    # Keep priority probes bounded even for a large import. Reserve one slot
    # each for a fresh revision and a due review, then drain oldest work.
    recent = db.execute(
        """SELECT w.work FROM (
               SELECT id,seq FROM memory_events WHERE project=? AND owner=?
               AND action<>'historical' ORDER BY seq DESC LIMIT 24
           ) e CROSS JOIN memory_work w ON w.event=e.id AND w.generation=?
           WHERE w.project=? AND w.owner=? AND w.state='queued'
             AND w.cause='incremental' AND w.due<=?
           ORDER BY e.seq DESC LIMIT 1""", (*who, generation, *who, now)
    ).fetchone()
    review = db.execute(
        """SELECT work FROM memory_work WHERE project=? AND owner=? AND generation=?
           AND cause='review' AND state IN ('queued','retry') AND due<=?
           ORDER BY due,rowid LIMIT 1""", (*who, generation, now)
    ).fetchone()
    priority = (recent[0] if recent else None, review[0] if review else None)
    rows = db.execute(
        """WITH candidates(work) AS (
               SELECT work FROM memory_work WHERE project=? AND owner=? AND generation=?
                 AND state IN ('queued','retry') AND due<=? ORDER BY due,rowid LIMIT ?
           )
           SELECT e.*,w.work,w.generation,w.cause AS 'trigger',w.attempts+1 AS attempts
           FROM memory_work w JOIN memory_events e
             ON e.id=w.event AND e.project=w.project AND e.owner=w.owner
           WHERE w.work IN (SELECT work FROM candidates UNION SELECT ? UNION SELECT ?)
           ORDER BY CASE w.work WHEN ? THEN 0 WHEN ? THEN 1 ELSE 2 END,w.due,w.rowid LIMIT ?""",
        (*who, generation, now, limit, *priority, *priority, limit),
    ).fetchall()
    claimed = []
    for row in rows:
        event = dict(row)
        if not current(db, who, event):
            db.execute("UPDATE memory_work SET state='stale',reason='superseded',due=0 WHERE work=?",
                       (event["work"],))
            continue
        db.execute("UPDATE memory_work SET state='running',attempts=attempts+1 WHERE work=?",
                   (event["work"],))
        claimed.append(event)
    return claimed


def finish(db, who, event, state, *, reason="", due=None):
    """Only the matching attempt can complete. Uncertain results are never retried."""
    if state not in {"done", "ignored", "failed", "unknown", "retry"}:
        raise ValueError("未知整理结果")
    if reason and reason not in _REASONS:
        raise ValueError("仅接受简短的整理原因代码")
    if not _enabled(db, who, event["generation"]) or not current(db, who, event):
        return False
    if state in ("done", "retry"):
        if due is None:
            due = _now(None) + (7 * 86400 if state == "done" else 60)
    else:
        due = 0
    return bool(db.execute(
        """UPDATE memory_work SET state=?,reason=?,due=? WHERE project=? AND owner=? AND work=?
           AND generation=? AND event=? AND state='running' AND attempts=?""",
        (state, reason or state, int(due), *who, event["work"], event["generation"],
         event["id"], event["attempts"]),
    ).rowcount)


def cancel(db, who):
    """Freeze the current policy version. A later version starts a new cursor."""
    db.execute("UPDATE memory_cursors SET suspended=1 WHERE project=? AND owner=?", who)
    return db.execute(
        """UPDATE memory_work SET state='cancelled',reason='policy',due=0
           WHERE project=? AND owner=? AND state IN ('queued','running','retry')""", who,
    ).rowcount


def recover(db):
    """Only interrupted *local* tasks can be reclaimed after process restart."""
    return db.execute(
        """UPDATE memory_work SET state='retry',reason='interrupted',due=0
           WHERE state='running' AND EXISTS (
             SELECT 1 FROM memory_cursors c JOIN members m ON m.project=c.project AND m.user=c.owner
             WHERE c.project=memory_work.project AND c.owner=memory_work.owner
               AND c.generation=memory_work.generation AND c.suspended=0)"""
    ).rowcount


def replay(db, who, event_id, generation):
    """Explicitly retry a known local failure. Never reopen a completed or unknown request."""
    if not _enabled(db, who, generation):
        return False
    row = db.execute(
        "SELECT * FROM memory_events WHERE project=? AND owner=? AND id=?", (*who, event_id),
    ).fetchone()
    if not row or not current(db, who, dict(row)):
        return False
    db.execute("UPDATE memory_cursors SET replays=replays+1 WHERE project=? AND owner=?", who)
    return bool(db.execute(
        """UPDATE memory_work SET state='queued',reason='replay',due=0
           WHERE project=? AND owner=? AND event=? AND generation=? AND state='failed'""",
        (*who, event_id, generation),
    ).rowcount)


def stats(db, who):
    """Return only counts and bounded category codes for this member's current version."""
    result = dict(total=0, events=0, active=0, queued=0, running=0, done=0, ignored=0, stale=0,
                  cancelled=0, retry=0, failed=0, unknown=0, review_due=0, scanned=0,
                  history_done=False, replays=0, reasons={}, sources={}, generation=0)
    if not _member(db, who):
        return result
    result["total"], result["active"] = db.execute(
        """SELECT count(*),count(*) FILTER (WHERE scope='private' AND status='active')
           FROM notes WHERE project=? AND owner=?""", who,
    ).fetchone()
    result["sources"] = dict(db.execute(
        "SELECT source,count(*) FROM memory_events WHERE project=? AND owner=? GROUP BY source", who,
    ))
    result["events"] = sum(result["sources"].values())
    cursor = _cursor(db, who)
    if not cursor:
        return result
    result.update(generation=cursor["generation"], scanned=cursor["scanned"],
                  history_done=bool(cursor["history_done"]), replays=cursor["replays"])
    for state, reason, count, due in db.execute(
        """SELECT state,reason,count(*),count(*) FILTER (WHERE state='done' AND due>0 AND due<=?)
           FROM memory_work WHERE project=? AND owner=? AND generation=? GROUP BY state,reason""",
        (_now(None), *who, cursor["generation"]),
    ):
        result[state] += count
        if reason:
            result["reasons"][reason] = result["reasons"].get(reason, 0) + count
        result["review_due"] += due
    return result
