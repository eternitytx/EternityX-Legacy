"""Incremental, local-only projection of the current owner's private revisions."""

import sqlite3
import time

import agent_tools
import automation_policy as policy
from file_guard import local_scan
import managed_evidence
import memory_events


BUCKETS = ("project", "preference", "decision", "experience", "entity", "event", "fact", "review")
BATCH = 8
REVIEW_SECONDS = 24 * 60 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS catalog_entries(
    project TEXT NOT NULL, owner TEXT NOT NULL, note TEXT NOT NULL,
    revision INTEGER NOT NULL, event TEXT NOT NULL, generation INTEGER NOT NULL,
    bucket TEXT NOT NULL, topic TEXT NOT NULL, reason TEXT NOT NULL, updated INTEGER NOT NULL,
    PRIMARY KEY(project,owner,note),
    CHECK(bucket IN ('','project','preference','decision','experience','entity','event','fact','review')),
    CHECK(bucket='project' OR topic=''), CHECK(bucket<>'' OR reason='')
);
CREATE INDEX IF NOT EXISTS catalog_due ON catalog_entries(project,owner,updated,note);
CREATE INDEX IF NOT EXISTS catalog_event ON catalog_entries(event);
CREATE INDEX IF NOT EXISTS catalog_note ON catalog_entries(note);
CREATE TRIGGER IF NOT EXISTS catalog_leave AFTER DELETE ON members BEGIN
    DELETE FROM catalog_entries WHERE project=OLD.project AND owner=OLD.user;
END;
CREATE TRIGGER IF NOT EXISTS catalog_member_change AFTER UPDATE OF project,user,role ON members BEGIN
    DELETE FROM catalog_entries WHERE project=OLD.project AND owner=OLD.user;
END;
CREATE TRIGGER IF NOT EXISTS catalog_policy_delete AFTER DELETE ON automation_modes BEGIN
    DELETE FROM catalog_entries WHERE project=OLD.project AND owner=OLD.owner;
END;
CREATE TRIGGER IF NOT EXISTS catalog_policy_update AFTER UPDATE ON automation_modes
WHEN OLD.mode<>NEW.mode OR NEW.mode NOT IN ('local','managed') OR OLD.generation<>NEW.generation
     OR OLD.project<>NEW.project OR OLD.owner<>NEW.owner BEGIN
    DELETE FROM catalog_entries WHERE project=OLD.project AND owner=OLD.owner;
END;
CREATE TRIGGER IF NOT EXISTS catalog_policy_insert AFTER INSERT ON automation_modes BEGIN
    DELETE FROM catalog_entries WHERE project=NEW.project AND owner=NEW.owner
        AND (generation<>NEW.generation OR NEW.mode NOT IN ('local','managed'));
END;
CREATE TRIGGER IF NOT EXISTS catalog_network_off AFTER INSERT ON memory_revoked BEGIN
    DELETE FROM catalog_entries WHERE event IN (SELECT id FROM memory_events WHERE client=NEW.client);
END;
CREATE TRIGGER IF NOT EXISTS catalog_writer_off AFTER DELETE ON clients WHEN OLD.access='write' BEGIN
    DELETE FROM catalog_entries WHERE event IN (SELECT id FROM memory_events WHERE client=OLD.id);
END;
"""
# Store uses INSERT OR REPLACE. SQLite does not always fire a DELETE trigger for it.
for _table, _key in (("notes", "note"), ("memory_events", "event")):
    for _op, _ref in (("INSERT", "NEW"), ("UPDATE", "OLD"), ("DELETE", "OLD")):
        SCHEMA += f"""
        CREATE TRIGGER IF NOT EXISTS catalog_{_table}_{_op} AFTER {_op} ON {_table} BEGIN
            DELETE FROM catalog_entries WHERE {_key}={_ref}.id;
        END;
        """


# A matching row, including a restricted row, is the durable completion marker.
# Never synthesize a missing event or move the existing learning queue's cursor.
_MISSING = """
    SELECT e.* FROM memory_events e
    JOIN notes n ON n.id=e.note AND n.revision=e.revision AND n.project=e.project AND n.owner=e.owner
    LEFT JOIN catalog_entries c ON c.project=e.project AND c.owner=e.owner AND c.note=e.note
        AND c.revision=e.revision AND c.event=e.id AND c.generation=?
    WHERE e.project=? AND e.owner=? AND n.scope='private' AND n.status='active' AND c.note IS NULL
"""
_DUE = """
    SELECT e.* FROM catalog_entries c
    JOIN memory_events e ON e.id=c.event AND e.note=c.note AND e.revision=c.revision
        AND e.project=c.project AND e.owner=c.owner
    JOIN notes n ON n.id=c.note AND n.revision=c.revision AND n.project=c.project AND n.owner=c.owner
    WHERE c.project=? AND c.owner=? AND c.generation=? AND {deadline}
        AND n.scope='private' AND n.status='active'
    ORDER BY c.updated,c.note LIMIT 2
"""


def _batch(db, who, generation, now):
    # Optional protections are installed by the queue, not by a bare Store.
    # Prioritize withdrawing labels even if the ordinary review is not due.
    guards = []
    for table, condition in (
        ("agent_private", "p.note=c.note AND p.project=c.project AND p.owner=c.owner"),
        ("memory_learning_fence", "e.source='learning' AND p.client=e.client AND e.seq<=p.max_seq"),
    ):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            guards.append(f"EXISTS(SELECT 1 FROM {table} p WHERE {condition})")
    deadline = "c.updated<=?"
    if guards:
        deadline = "((c.bucket<>'' AND (" + " OR ".join(guards) + ")) OR c.updated<=?)"
    due = db.execute(_DUE.format(deadline=deadline), (*who, generation, now - REVIEW_SECONDS)).fetchall()
    room = BATCH - len(due)
    recent = db.execute(_MISSING + " AND e.action<>'historical' ORDER BY e.seq DESC LIMIT ?",
                        (generation, *who, room - 1))
    chosen = {r["id"]: dict(r) for r in recent}
    # Reserve one place for old work even during continuous incoming traffic.
    for row in db.execute(_MISSING + " ORDER BY e.seq LIMIT ?", (generation, *who, room)):
        chosen[row["id"]] = dict(row)
        if len(chosen) == room:
            break
    return [*chosen.values(), *(dict(r) for r in due)]


def _fields(result):
    if not isinstance(result, dict) or result.get("bucket") not in BUCKETS:
        return "", "", ""
    bucket = result["bucket"]
    topic = result.get("topic") if bucket == "project" else ""
    reason = result.get("reason")
    if (not isinstance(topic, str) or not isinstance(reason, str) or not reason.strip()
            or (bucket == "project" and not topic.strip()) or not (topic + reason).isprintable()
            or agent_tools.sensitive(topic + "\n" + reason)):
        return "", "", ""
    return bucket, topic, reason


def tick(store):
    """Process at most one small batch. A concurrent write wins, retry on a later tick."""
    import auto_catalog

    with store.db() as db:
        db.execute("PRAGMA busy_timeout=50")
        targets = policy.targets(db)
        if not targets:
            return False
        offset = getattr(store, "_catalog_offset", 0) % len(targets)
        for i, who in enumerate(targets[offset:] + targets[:offset]):
            # Deferred transaction: publication upgrades this exact read snapshot.
            # SQLite rejects an upgrade across a competing commit. No write lock
            # while computing weights, inspecting text or deriving categories.
            db.execute("BEGIN")
            mode = policy.record(db, who)
            if not mode or mode["mode"] not in ("local", "managed") or not policy.allows(db, who, "maintain"):
                db.rollback()
                continue
            generation = mode["generation"]
            now = int(time.time())
            batch = _batch(db, who, generation, now)
            if not batch:
                db.rollback()
                continue
            store._catalog_offset = offset + i + 1
            rows = []
            with local_scan():
                hints = managed_evidence.weights(db, who)
                for event in batch:
                    result = None
                    if memory_events.current(db, who, event) and hints.get(event["note"], 1) > 0:
                        result = auto_catalog.resolve(db, who, event, hints)
                    rows.append((*who, event["note"], event["revision"], event["id"], generation,
                                 *_fields(result), now))
            try:
                db.executemany("""INSERT OR REPLACE INTO catalog_entries
                    (project,owner,note,revision,event,generation,bucket,topic,reason,updated)
                    VALUES(?,?,?,?,?,?,?,?,?,?)""", rows)
                db.commit()
            except sqlite3.OperationalError as exc:
                db.rollback()
                if (getattr(exc, "sqlite_errorcode", 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    return False
                raise
            return True
    return False
