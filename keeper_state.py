"""Durable, local maintenance. Consent is scoped to a member and concrete client."""

import json
import time

import agent_models
from memory import digest, stamp
from file_guard import local_scan

SCHEMA = """
CREATE TABLE IF NOT EXISTS keeper_settings(
    project TEXT,owner TEXT,enabled INTEGER,cloud INTEGER,binding TEXT,due REAL,
    PRIMARY KEY(project,owner));
CREATE TABLE IF NOT EXISTS keeper_grants(
    project TEXT,owner TEXT,client TEXT PRIMARY KEY,created TEXT);
CREATE TABLE IF NOT EXISTS keeper_requests(job TEXT PRIMARY KEY, client TEXT);
CREATE TABLE IF NOT EXISTS keeper_goals(
    id TEXT PRIMARY KEY,project TEXT,owner TEXT,text TEXT,state TEXT,created TEXT);
CREATE TABLE IF NOT EXISTS keeper_events(
    project TEXT,owner TEXT,time TEXT,kind TEXT,detail TEXT);
CREATE INDEX IF NOT EXISTS keeper_log ON keeper_events(project,owner,time);
CREATE TRIGGER IF NOT EXISTS keeper_revoke AFTER DELETE ON clients BEGIN
    DELETE FROM keeper_grants WHERE client=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS keeper_network_revoked AFTER DELETE ON network_grants BEGIN
    DELETE FROM keeper_grants WHERE client=OLD.client_id;
END;
CREATE TRIGGER IF NOT EXISTS keeper_cancel AFTER DELETE ON keeper_grants BEGIN
    UPDATE agent_jobs SET state='cancelled',updated=strftime('%Y-%m-%dT%H:%M:%f+00:00','now')
      WHERE session=OLD.client AND id IN (SELECT job FROM keeper_requests WHERE client=OLD.client)
      AND state IN ('queued','checking','thinking','verifying');
END;
CREATE TRIGGER IF NOT EXISTS keeper_forget AFTER DELETE ON agent_jobs BEGIN
    DELETE FROM keeper_requests WHERE job=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS keeper_removed AFTER DELETE ON members BEGIN
    DELETE FROM keeper_settings WHERE project=OLD.project AND owner=OLD.user;
    DELETE FROM keeper_grants WHERE project=OLD.project AND owner=OLD.user;
    DELETE FROM keeper_goals WHERE project=OLD.project AND owner=OLD.user;
    DELETE FROM keeper_events WHERE project=OLD.project AND owner=OLD.user;
END;
""" + "".join(
    f"""
CREATE TRIGGER IF NOT EXISTS keeper_changed_{event} AFTER {event} ON notes
WHEN {n}.scope='private'
BEGIN
    UPDATE keeper_settings SET due=0
        WHERE project={n}.project AND owner={n}.owner AND enabled=1;
END;
"""
    for event, n in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD"))
)


def binding(providers):
    return digest(
        json.dumps([[key, m.model, m.url, str(m.key_path)] for key, m in sorted(providers.items())])
    )


def record(db, who, kind, detail):
    db.execute("INSERT INTO keeper_events VALUES(?,?,?,?,?)", (*who, stamp(), kind, detail))
    db.execute(
        """DELETE FROM keeper_events WHERE rowid IN
        (SELECT rowid FROM keeper_events WHERE project=? AND owner=? ORDER BY rowid DESC LIMIT -1 OFFSET 500)""",
        who,
    )


def settings(db, who, providers):
    row = db.execute("SELECT * FROM keeper_settings WHERE project=? AND owner=?", who).fetchone()
    return dict(
        enabled=bool(row and row["enabled"]),
        cloud=bool(row and row["cloud"] and providers and row["binding"] == binding(providers)),
    )


def configure(db, who, providers, enabled, cloud):
    if cloud:
        agent_models.selection(providers, "progressive")
    if not cloud or not settings(db, who, providers)["cloud"]:
        import device_policy

        # Preserve the device preference while global consultation is off.
        # An explicit client revocation deletes it and is never backfilled.
        sql = "DELETE FROM keeper_grants WHERE project=? AND owner=?"
        if device_policy.installed(db):
            sql += " AND NOT EXISTS (SELECT 1 FROM device_clients d WHERE d.client=keeper_grants.client)"
        db.execute(sql, who)
        db.execute(
            """UPDATE agent_jobs SET state='cancelled',updated=? WHERE project=? AND owner=?
         AND id IN (SELECT job FROM keeper_requests)
         AND state IN ('queued','checking','thinking','verifying')""",
            (stamp(), *who),
        )
    db.execute(
        "INSERT OR REPLACE INTO keeper_settings VALUES(?,?,?,?,?,0)",
        (*who, enabled, cloud, binding(providers)),
    )
    record(
        db,
        who,
        "授权",
        f"本地巡检{'开启' if enabled else '关闭'}，云端咨询{'开启' if cloud else '关闭'}",
    )


def clients(db, who):
    import device_registry
    return device_registry.with_hosts(db, who, [
        dict(id=r[0], client=r[1], access=r[2], enabled=bool(r[3]))
        for r in db.execute(
            """SELECT c.id,c.client,c.access,g.client IS NOT NULL AND EXISTS
             (SELECT 1 FROM keeper_settings k WHERE k.project=c.project AND k.owner=c.user AND k.cloud=1)
         FROM clients c
         LEFT JOIN keeper_grants g ON c.id=g.client AND c.project=g.project AND c.user=g.owner
         WHERE c.project=? AND c.user=? AND c.private=1 AND c.access IN ('read','write')
         AND (c.expires=0 OR c.expires>?) ORDER BY c.created DESC""",
            (*who, time.time()),
        )
    ])


def grant(db, who, providers, uid, enabled):
    if uid not in {c["id"] for c in clients(db, who)}:
        raise PermissionError("客户端不属于当前私人空间或已失效。")
    if enabled:
        if not settings(db, who, providers)["cloud"]:
            raise PermissionError("请先开启云端咨询。")
        db.execute("INSERT OR IGNORE INTO keeper_grants VALUES(?,?,?,?)", (*who, uid, stamp()))
    else:
        db.execute(
            "DELETE FROM keeper_grants WHERE project=? AND owner=? AND client=?", (*who, uid)
        )
    record(db, who, "客户端", "已授权云端咨询" if enabled else "已撤回云端咨询")


def permitted(db, who, providers, uid):
    if not settings(db, who, providers)["cloud"]:
        return False
    return bool(
        db.execute(
            """SELECT 1 FROM clients c JOIN members m ON c.project=m.project AND c.user=m.user
        WHERE c.project=? AND c.user=? AND c.id=? AND c.private=1 AND (c.expires=0 OR c.expires>?)
        AND (c.access='studio' OR (c.access IN ('read','write') AND EXISTS
        (SELECT 1 FROM keeper_grants g WHERE g.project=c.project AND g.owner=c.user AND g.client=c.id)))""",
            (*who, uid, time.time()),
        ).fetchone()
    )


@local_scan()
def run(db, actor):
    import adaptation
    import atlas
    import evolution

    who = actor["project"], actor["user"]
    tree = atlas.refresh(db, actor)
    graph = evolution.handle(db, actor, {"op": "evolution.scan"})
    adaptation.tick(db, actor)
    count = len(graph["conflicts"])
    pending = db.execute(
        "SELECT count(*) FROM keeper_goals WHERE project=? AND owner=? AND state='open'", who
    ).fetchone()[0]
    detail = f"目录 {len(tree['nodes'])} 个，待核对冲突 {count} 项，未完成目标 {pending} 项"
    record(db, who, "巡检", detail)
    db.execute(
        "UPDATE keeper_settings SET due=? WHERE project=? AND owner=?", (time.time() + 3600, *who)
    )
    return dict(detail=detail, conflicts=count, pending=pending)


def tick(store):
    """One due owner per pass, without retaining a browser session or creating a new one."""
    sql = """SELECT k.project,k.owner FROM keeper_settings k JOIN members m ON k.project=m.project AND k.owner=m.user
           WHERE k.enabled=1 AND k.due<=? AND NOT EXISTS
           (SELECT 1 FROM automation_modes a WHERE a.project=k.project AND a.owner=k.owner
            AND a.mode='paused') AND NOT EXISTS (
                SELECT 1 FROM automation_holds h WHERE h.project=k.project AND h.owner=k.owner
                AND h.suspended=1) ORDER BY k.due LIMIT 1"""
    with store.db() as db:
        if not db.execute(sql, (time.time(),)).fetchone():
            return
    with store.db(True) as db:
        row = db.execute(sql, (time.time(),)).fetchone()
        if not row:
            return
        actor = dict(project=row[0], user=row[1], access="studio", private=1)
        db.execute("SAVEPOINT maintenance")
        try:
            run(db, actor)
        except Exception:
            db.execute("ROLLBACK TO maintenance")
            db.execute(
                "UPDATE keeper_settings SET due=? WHERE project=? AND owner=?",
                (time.time() + 300, *row),
            )
            record(db, tuple(row), "巡检", "本次巡检已回退，五分钟后重试。")
        db.execute("RELEASE maintenance")
