"""Correlate a paired read with the two existing delivery phases, never by clock or label."""

import json
import sqlite3
import time

import automation_policy as policy
from adapters.recall.activity import verify_turn

RETENTION = 72 * 3600
CAPACITY = 512

SCHEMA = """
CREATE TABLE IF NOT EXISTS automation_turns(
    call TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL, client TEXT NOT NULL,
    channel TEXT NOT NULL, generation INTEGER NOT NULL, received INTEGER NOT NULL,
    immediate TEXT NOT NULL, complete TEXT NOT NULL, UNIQUE(client,complete)
);
CREATE INDEX IF NOT EXISTS turn_instant ON automation_turns(client,immediate) WHERE immediate<>'-';
CREATE INDEX IF NOT EXISTS turn_age ON automation_turns(received);
CREATE INDEX IF NOT EXISTS turn_window ON automation_turns(client,received DESC);
CREATE TRIGGER IF NOT EXISTS turn_forget AFTER DELETE ON calls BEGIN
    DELETE FROM automation_turns WHERE call=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS turn_leave AFTER DELETE ON members BEGIN
    DELETE FROM automation_turns WHERE project=OLD.project AND owner=OLD.user;
END;
CREATE TRIGGER IF NOT EXISTS turn_remove AFTER DELETE ON clients BEGIN
    DELETE FROM automation_turns WHERE client=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS turn_network_off AFTER DELETE ON network_grants BEGIN
    DELETE FROM automation_turns WHERE client=OLD.client_id;
END;
CREATE TRIGGER IF NOT EXISTS turn_unpair AFTER DELETE ON learn_installations BEGIN
    DELETE FROM automation_turns WHERE client=OLD.client;
END;
CREATE TRIGGER IF NOT EXISTS turn_rotate AFTER UPDATE OF paused,verifier ON learn_installations BEGIN
    DELETE FROM automation_turns WHERE client=OLD.client;
END;
CREATE TRIGGER IF NOT EXISTS turn_source_off AFTER UPDATE OF channel,enabled,device ON learn_clients BEGIN
    DELETE FROM automation_turns WHERE client=OLD.client;
END;
CREATE TRIGGER IF NOT EXISTS turn_capture_off AFTER UPDATE OF enabled ON learn_settings
WHEN NEW.enabled=0 BEGIN
    DELETE FROM automation_turns WHERE project=NEW.project AND owner=NEW.owner;
END;
"""


def record(db, actor, signed, query, branch, limit, call):
    """Only admit real, current paired callbacks. A malformed extra header never breaks local search."""
    from adapters.recall.learning import permitted_turn
    import learn_store as records

    if not signed or len(signed) > 240 or not actor.get("id") or actor["access"] != "write":
        return False
    try:
        who = records.authorize(db, actor)
        uid = actor["id"]
        now = int(time.time())
        if not policy.paired(db, who, uid) or not policy.allows(db, who, "learn", client=uid):
            return False
        grant = db.execute("""SELECT i.verifier,c.channel FROM learn_installations i
            JOIN learn_clients c ON c.client=i.client WHERE i.client=?""", (uid,)).fetchone()
        if not grant or not permitted_turn(query):
            return False
        link = verify_turn(signed, grant["verifier"], grant["channel"], query, branch, limit, now)
        if not link:
            return False
        fresh = db.execute("""INSERT OR IGNORE INTO automation_turns
            (call,project,owner,client,channel,generation,received,immediate,complete)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            (call, *who, uid, grant["channel"], policy.generation(db, who), now, *link)).rowcount
        if fresh:
            db.execute("""DELETE FROM automation_turns WHERE rowid IN
                (SELECT rowid FROM automation_turns WHERE client=?
                 ORDER BY received DESC,rowid DESC LIMIT -1 OFFSET ?)""", (uid, CAPACITY))
        return bool(fresh)
    except (ImportError, sqlite3.Error, KeyError, ValueError, TypeError, PermissionError):
        return False


def prune(store):
    cutoff = int(time.time()) - RETENTION
    with store.db() as db:
        if db.execute("SELECT 1 FROM automation_turns WHERE received<? LIMIT 1", (cutoff,)).fetchone():
            db.execute("DELETE FROM automation_turns WHERE received<?", (cutoff,))


def summary(db, who, items):
    """Group by actual read, not by number of fragments. No inference about host adoption."""
    now = int(time.time())
    generation = policy.generation(db, who)
    recent = {item["id"]: item for item in items if item["evidence"]}
    totals = dict(reads=0, returned=0, linked=0, written=0, pending=0, hours=RETENTION // 3600,
                  capacity=CAPACITY, local=0, flash=0, astra=0, supplemented=0, timeout=0,
                  known_tokens=0, unknown_usage=0, alias=0, new=0, prior_absent=0, prior_returned=0)
    clients = db.execute("""SELECT client FROM learn_clients WHERE project=? AND owner=?
                            AND enabled=1 AND channel IN ('codex','hermes')""", who).fetchall()
    for uid, in clients:
        if not policy.paired(db, who, uid):
            continue
        rows = db.execute("""SELECT t.call,t.channel,c.hits,e.id,e.status,e.action,e.note,e.previous_revision,
             json_extract(r.statistics,'$.lookup') plan,json_extract(r.statistics,'$.confirmed_alias') alias,
             l.provider,l.total_tokens
             FROM automation_turns t JOIN calls c ON c.id=t.call AND c.project=t.project AND c.user=t.owner
             LEFT JOIN retrieval_traces r ON r.call_id=t.call
             LEFT JOIN agent_ledger l ON l.job=t.call AND l.project=t.project AND l.owner=t.owner
             LEFT JOIN learn_events e ON e.project=t.project AND e.owner=t.owner AND e.client=t.client
                  AND e.channel=t.channel AND e.event IN (t.immediate,t.complete)
                  AND EXISTS(SELECT 1 FROM managed_capture m WHERE m.event=e.id AND m.generation=t.generation)
             WHERE t.project=? AND t.owner=? AND t.client=? AND t.generation=? AND t.received BETWEEN ? AND ?
             ORDER BY t.received DESC,t.rowid DESC""", (*who, uid, generation, now - RETENTION, now))
        current = None
        for r in rows:
            if current != r["call"]:
                current = r["call"]
                hits = json.loads(r["hits"])
                totals["reads"] += 1
                totals["returned"] += bool(hits)
                totals["alias"] += bool(r["alias"])
                totals[r["provider"] or "local"] += 1
                if r["provider"]:
                    plan = json.loads(r["plan"] or "{}")
                    totals["supplemented"] += plan.get("added", 0) > 0
                    totals["timeout"] += plan.get("state") == "timeout"
                    totals["known_tokens"] += r["total_tokens"] or 0
                    totals["unknown_usage"] += r["total_tokens"] is None
                counted = set()
            if not r["id"]:
                continue
            flags = {"linked"}
            if r["status"] == "pending":
                flags.add("pending")
            if r["status"] in {"added", "updated", "merged", "retired"}:
                flags.add("written")
            for name in flags - counted:
                totals[name] += 1
            counted.update(flags)
            prior, target = r["previous_revision"], "unknown"
            if prior and r["note"]:
                matched = any(h["id"] == r["note"] and h["revision"] == prior for h in hits)
                target = "returned" if matched else "not_returned"
                if "written" in flags:
                    totals["prior_returned" if matched else "prior_absent"] += 1
            elif r["status"] == "added":
                target = "new"
                totals["new"] += 1
            if r["id"] in recent:
                recent[r["id"]]["retrieval"] = dict(returned=len(hits), target=target)
    return totals
