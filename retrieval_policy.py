"""Owner opt-in and revocable, immutable retrieval versions. No model can grant a scope."""
import json
import logging
import time

import adaptation
import astra_daily
import automation_policy as policy
import daily_full
import lookup_policy
from memory import digest, new_id, stamp
import retrieval_brain

LOG = logging.getLogger(__name__)
DEFAULT = dict(weight=1., flash="standard")
MIN_GROUPS = 6
METRICS = ("n", "before", "after", "regressions", "saved_before", "saved_after", "unsafe")
SCHEMA = """
CREATE TABLE IF NOT EXISTS retrieval_consents(
 project TEXT NOT NULL, owner TEXT NOT NULL, nonce TEXT NOT NULL, binding TEXT NOT NULL,
 issued REAL NOT NULL, PRIMARY KEY(project,owner)
);
CREATE TABLE IF NOT EXISTS retrieval_experiments(
 id TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL, day TEXT NOT NULL,
 state TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', consent TEXT NOT NULL,
 scope TEXT NOT NULL, parent TEXT NOT NULL, baseline TEXT NOT NULL, candidate TEXT NOT NULL,
 choice TEXT NOT NULL DEFAULT '', train INTEGER NOT NULL DEFAULT 0, holdout INTEGER NOT NULL DEFAULT 0,
 refs TEXT NOT NULL DEFAULT '[]', train_refs TEXT NOT NULL DEFAULT '[]', report TEXT NOT NULL DEFAULT '{}',
 training TEXT NOT NULL DEFAULT '{}', signature TEXT NOT NULL DEFAULT '', updated TEXT NOT NULL,
 UNIQUE(project,owner,day)
);
CREATE UNIQUE INDEX IF NOT EXISTS retrieval_one_active ON retrieval_experiments(project,owner)
 WHERE state='active';
CREATE TABLE IF NOT EXISTS retrieval_groups(
 project TEXT NOT NULL, owner TEXT NOT NULL, key TEXT NOT NULL, job TEXT NOT NULL,
 PRIMARY KEY(project,owner,key)
);
CREATE TABLE IF NOT EXISTS retrieval_changes(
 project TEXT NOT NULL, owner TEXT NOT NULL, job TEXT NOT NULL, action TEXT NOT NULL,
 restored TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS retrieval_events ON retrieval_changes(project,owner,job);
CREATE TRIGGER IF NOT EXISTS retrieval_revoke AFTER DELETE ON retrieval_consents BEGIN
 UPDATE retrieval_experiments SET state=CASE state WHEN 'active' THEN 'rolled_back' ELSE 'stale' END,
    reason='disabled',updated=strftime('%Y-%m-%dT%H:%M:%f+00:00','now')
 WHERE project=OLD.project AND owner=OLD.owner
 AND state IN ('checking','deciding','validating','active','previous');
END;
CREATE TRIGGER IF NOT EXISTS retrieval_deep_stop AFTER DELETE ON automation_lookup_grants BEGIN
 DELETE FROM retrieval_consents WHERE project=OLD.project AND owner=OLD.owner;
END;
CREATE TRIGGER IF NOT EXISTS retrieval_daily_stop AFTER DELETE ON astra_daily_schedule BEGIN
 DELETE FROM retrieval_consents WHERE project=OLD.project AND owner=OLD.owner;
END;
CREATE TRIGGER IF NOT EXISTS retrieval_forget AFTER DELETE ON members BEGIN
 DELETE FROM retrieval_consents WHERE project=OLD.project AND owner=OLD.user;
 DELETE FROM retrieval_experiments WHERE project=OLD.project AND owner=OLD.user;
 DELETE FROM retrieval_groups WHERE project=OLD.project AND owner=OLD.user;
 DELETE FROM retrieval_changes WHERE project=OLD.project AND owner=OLD.user;
END;
"""


def _hash(value):
    return digest(json.dumps(value, sort_keys=True))


def _consent(db, who):
    return db.execute("SELECT * FROM retrieval_consents WHERE project=? AND owner=?", who).fetchone()


def selected(db, who):
    return db.execute("""SELECT * FROM retrieval_experiments
        WHERE project=? AND owner=? AND state='active'""", who).fetchone()


def authority(db, queue, who, clients=None):
    """Freeze the *actual* set of signed installations. Re-enrollment is never an implicit extension."""
    if (policy.mode(db, who) != "managed" or policy.hold.daily_paused(db, who)
            or not astra_daily.active(db, who, queue) or adaptation._live(db, who)):
        return ""
    active = clients if clients is not None else lookup_policy.scope(db, queue, who)[0]["active"]
    if not active:
        return ""
    grants = [tuple(r) for r in db.execute("""SELECT client,binding,nonce FROM automation_lookup_grants
              WHERE project=? AND owner=? ORDER BY client""", who) if r[0] in active]
    return _hash([who, policy.generation(db, who), grants]) if len(grants) == len(active) else ""


def configure(db, queue, who, enabled):
    if not db.in_transaction or type(enabled) is not bool:
        raise ValueError("需要确认自动优化范围")
    if enabled:
        binding = authority(db, queue, who)
        if not binding:
            raise ValueError("请先核对每日整理、自动深查和人工检索策略")
        current = _consent(db, who)
        if current and binding == current["binding"]:
            return
    db.execute("DELETE FROM retrieval_consents WHERE project=? AND owner=?", who)
    if enabled:
        db.execute("INSERT INTO retrieval_consents VALUES(?,?,?,?,?)", (*who, new_id(), binding, time.time()))
    queue._optimization_check = 0


def scope(db, queue, who, consent):
    """Changing a project exception, daily read licence or embedding invalidates a calibration."""
    exceptions = [tuple(r) for r in db.execute(
        "SELECT topic,provider,binding FROM project_briefs WHERE project=? AND owner=? ORDER BY topic", who)]
    return _hash(["ranking-v1", consent, daily_full.access(db, who, queue), queue.store.encoder.key, exceptions])


def lease(db, queue, who):
    grant = _consent(db, who)
    if not grant or grant["binding"] != authority(db, queue, who):
        return None
    hold = policy.hold.state(db, who)
    setting = astra_daily._setting(db, who)
    return (grant["nonce"], scope(db, queue, who, grant["nonce"]),
            hold["version"] if hold else "", setting["version"])


def variants(base):
    return {**{name: dict(base, weight=w) for name, w in retrieval_brain.WEIGHTS.items() if w != base["weight"]},
            **{mode: dict(base, flash=mode) for mode in retrieval_brain.ROUTES if mode != base["flash"]}}


def _decode(raw):
    config = json.loads(raw)
    if (type(config) is not dict or config.keys() != DEFAULT.keys() or config["flash"] not in retrieval_brain.ROUTES
            or type(config["weight"]) not in (int, float) or config["weight"] not in retrieval_brain.WEIGHTS.values()):
        raise ValueError("检索版本无效")
    return config


def _quality(row, count):
    return (row.get("n") == count and count >= MIN_GROUPS and
            all(type(row.get(k)) is int and 0 <= row[k] <= count for k in METRICS)
            and row["saved_before"] <= row["before"] and row["saved_after"] <= row["after"]
            and not row["regressions"] and not row["unsafe"])


def improves(row, count, *, independent=False):
    if not _quality(row, count):
        return False
    gain = row["after"] - row["before"]
    saved = row["saved_after"] - row["saved_before"]
    return gain >= 0 and saved >= 0 and max(gain, saved) >= (count * .05 if independent else 1)


def regresses(row, count):
    return (not _quality(row, count) or row["after"] < row["before"]
            or row["saved_after"] < row["saved_before"])


def valid(db, queue, who, row, binding):
    import retrieval_replay
    if not row or not binding or (row["consent"], row["scope"]) != binding[:2]:
        return False
    if (variants(_decode(row["baseline"])).get(row["choice"]) != _decode(row["candidate"])
            or not improves(json.loads(row["report"]), row["holdout"], independent=True)
            or not improves(json.loads(row["training"]).get(row["choice"], {}), row["train"])):
        return False
    if not db.execute("""SELECT 1 FROM agent_ledger WHERE project=? AND owner=? AND job=?
                          AND provider='astra' AND status='ok'""", (*who, row["id"])).fetchone():
        return False
    refs = json.loads(row["refs"])
    return bool(refs and retrieval_replay.live(db, queue.store, who, refs))


def current(db, queue, actor, call, query, branch, sent):
    """A signed new read is necessary. Failure here must not disable ordinary local recall."""
    if not queue or not actor.get("private"):
        return None
    try:
        who = actor["project"], actor["user"]
        row = selected(db, who)
        if not row:
            return None
        grant = _consent(db, who)
        if not grant or sent < grant["issued"] or not lookup_policy.permit(
                db, queue, actor, call, query, branch, sent):
            return None
        if valid(db, queue, who, row, lease(db, queue, who)):
            return dict(id=row["id"], **_decode(row["candidate"]))
    except Exception as exc:
        LOG.warning("Retrieval policy unavailable (%s)", type(exc).__name__)
    return None


def rollback(db, queue, who, uid, reason):
    """Undo just the current version. A retired or unauthorized parent cannot be resurrected."""
    row = selected(db, who)
    if not row or row["id"] != uid:
        raise ValueError("检索版本已变化，请刷新后重试")
    at = stamp()
    db.execute("UPDATE retrieval_experiments SET state='rolled_back',reason=?,updated=? WHERE id=?",
               (reason, at, uid))
    restored = ""
    if row["parent"]:
        parent = db.execute("""SELECT * FROM retrieval_experiments
            WHERE project=? AND owner=? AND id=? AND state='previous'""", (*who, row["parent"])).fetchone()
        if valid(db, queue, who, parent, lease(db, queue, who)):
            restored = parent["id"]
            db.execute("UPDATE retrieval_experiments SET state='active',updated=? WHERE id=?", (at, restored))
    db.execute("INSERT INTO retrieval_changes VALUES(?,?,?,?,?,?)", (*who, uid, reason, restored, at))
    return restored


def _statistics(db, who, uid):
    """Short signed-read window. A saved call is operational telemetry only, never relevance."""
    import retrieval_feedback
    summary = dict(reads=0, preflight=0, saved=0, errors=0, slow=0)
    if not uid:
        return summary
    now = int(time.time())
    rows = db.execute("""SELECT json_extract(r.statistics,'$.optimization') AS info
        FROM automation_turns t JOIN retrieval_traces r ON r.call_id=t.call
        JOIN automation_lookup_grants g ON g.client=t.client AND g.project=t.project AND g.owner=t.owner
        WHERE t.project=? AND t.owner=? AND t.generation=? AND t.received BETWEEN ? AND ?
          AND json_extract(r.statistics,'$.optimization.id')=? ORDER BY t.received DESC,t.rowid DESC""",
        (*who, policy.generation(db, who), now-retrieval_feedback.RETENTION, now, uid))
    for raw, in rows:
        info = json.loads(raw)
        summary["reads"] += 1
        if info.get("preflight"):
            summary["preflight"] += 1
            summary["saved"] += bool(info.get("saved"))
            summary["errors"] += bool(info.get("error"))
            if summary["preflight"] <= 5 and info.get("ms", 0) >= 500:
                summary["slow"] += 1
    return summary


def guard(db, queue, who, row, binding):
    if not valid(db, queue, who, row, binding):
        return "evidence"
    stats = _statistics(db, who, row["id"])
    if stats["errors"] >= 3 or stats["slow"] >= 3:
        return "latency"
    return ""


def _history(db, who):
    rows = db.execute("""SELECT e.*,l.status,l.total_tokens,d.returned_model
        FROM retrieval_experiments e LEFT JOIN agent_ledger l ON l.job=e.id
          AND l.project=e.project AND l.owner=e.owner AND l.provider='astra'
        LEFT JOIN agent_dispatch d ON d.job=e.id AND d.provider='astra'
        WHERE e.project=? AND e.owner=? AND (e.state='active' OR e.id IN (
            SELECT id FROM retrieval_experiments WHERE project=? AND owner=?
            ORDER BY updated DESC,day DESC LIMIT 14))
        ORDER BY e.updated DESC,e.day DESC""", (*who, *who))
    for r in rows:
        yield dict(id=r["id"], day=r["day"], state=r["state"], reason=r["reason"], choice=r["choice"],
                   before=_decode(r["baseline"]), after=_decode(r["candidate"]), train=r["train"],
                   holdout=r["holdout"], report=json.loads(r["report"]), called=r["status"] is not None,
                   training=json.loads(r["training"]).get(r["choice"], {}),
                   tokens=r["total_tokens"], model=r["returned_model"], updated=r["updated"])


def overview(db, queue, who, clients):
    grant = _consent(db, who)
    row = selected(db, who)
    allowed = authority(db, queue, who, clients)
    paused = policy.hold.daily_paused(db, who) or policy.hold.suspended(db, who)
    reason = ("paused" if paused else "manual" if adaptation._live(db, who)
              else "scope" if not allowed or grant and allowed != grant["binding"] else "ready" if grant else "off")
    current_id = ""
    config = DEFAULT
    if row and reason == "ready" and valid(db, queue, who, row, lease(db, queue, who)):
        config, current_id = _decode(row["candidate"]), row["id"]
    info = dict(enabled=bool(grant), available=bool(allowed), active=reason == "ready", reason=reason,
                connections=len(clients), policy=dict(id=current_id, **config),
                history=list(_history(db, who)), usage=_statistics(db, who, current_id))
    return info, _hash([grant["nonce"] if grant else "", reason, current_id])
