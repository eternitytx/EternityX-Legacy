"""Daily private project register. Store decisions on revisions, never generated facts."""
import json
import time

import agent_ledger
import agent_policy
import astra_decisions as decisions
import agent_models
import project_inventory as inventory
import project_reasoning as brain
from file_guard import local_scan
from history_review import digest
from memory import new_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS astra_project_runs(
 project TEXT, owner TEXT, grant_id TEXT, day TEXT, part INTEGER, job TEXT UNIQUE, signature TEXT NOT NULL,
 state TEXT NOT NULL, result TEXT NOT NULL, started INTEGER NOT NULL,
 PRIMARY KEY(project,owner,grant_id,day,part));
CREATE TRIGGER IF NOT EXISTS astra_projects_forget AFTER DELETE ON members BEGIN
 DELETE FROM astra_project_runs WHERE project=OLD.project AND owner=OLD.user;
END;
CREATE TABLE IF NOT EXISTS astra_project_scans(
 project TEXT, owner TEXT, grant_id TEXT, day TEXT, scan TEXT UNIQUE, state TEXT NOT NULL,
 scanned INTEGER, eligible INTEGER, excluded TEXT, manifest TEXT, cursor INTEGER DEFAULT 0,
 analyzed INTEGER DEFAULT 0, archives TEXT DEFAULT '[]', failures INTEGER DEFAULT 0,
 updated INTEGER, PRIMARY KEY(project,owner,grant_id,day));
CREATE TABLE IF NOT EXISTS astra_project_steps(
 job TEXT PRIMARY KEY, scan TEXT, part INTEGER, phase TEXT, count INTEGER, state TEXT,
 result TEXT DEFAULT '[]');
CREATE INDEX IF NOT EXISTS project_scan_steps ON astra_project_steps(scan,part);
CREATE TRIGGER IF NOT EXISTS project_step_cleanup AFTER DELETE ON astra_project_scans BEGIN
 DELETE FROM astra_project_steps WHERE scan=OLD.scan;
END;
CREATE TRIGGER IF NOT EXISTS project_scan_revoke AFTER DELETE ON astra_delegation BEGIN
 DELETE FROM astra_project_scans WHERE project=OLD.project AND owner=OLD.owner;
END;
"""


def _scope(db, who, queue):
    import project_discovery
    if not project_discovery.enabled(db, who) or not decisions.enabled(db, who):
        return
    model = decisions._model(db, who, queue)
    if not model:
        return
    row = db.execute("""SELECT enabled_at,generation,consent,hour FROM astra_delegation
        JOIN astra_daily_access USING(project,owner) JOIN astra_daily_schedule USING(project,owner)
        WHERE project=? AND owner=?""", who).fetchone()
    return model, digest(list(row)[:3]), row["generation"], row["consent"], row["hour"]


def _day(db, who, scope):
    row = db.execute("""SELECT day FROM astra_daily_books WHERE project=? AND owner=?
        AND generation=? AND consent=? ORDER BY day DESC LIMIT 1""", (*who, *scope[2:4])).fetchone()
    return row and row[0]


def _current(db, run):
    return db.execute("""SELECT * FROM astra_project_scans WHERE project=? AND owner=?
                       AND grant_id=? AND day=?""", run).fetchone()


def _latest(db, args):
    return db.execute("""SELECT day,archives,scan FROM astra_project_scans WHERE project=? AND owner=?
        AND grant_id=? AND state='done' ORDER BY day DESC LIMIT 1""", args).fetchone()


def _legacy(db, args):
    """Recover previous names from the old hashed register, never use it to select inputs."""
    day = db.execute("""SELECT max(day) FROM astra_project_runs WHERE project=? AND owner=?
                     AND grant_id=? AND part=-1""", args).fetchone()[0]
    if not day:
        return []
    names = {digest([name, ""]): name for name, in db.execute("""SELECT DISTINCT topic FROM discovery_index
                    WHERE project=? AND owner=? AND topic<>'' AND decision<>'reject'""", args[:2])}
    result = []
    for raw, in db.execute("""SELECT result FROM astra_project_runs WHERE project=? AND owner=?
            AND grant_id=? AND day=? AND state='ok' ORDER BY part""", (*args, day)):
        for key, refs in json.loads(raw):
            if key in names and brain.safe_name(names[key]):
                result.append(dict(name=names[key], branch="", identity=key, refs=[
                    dict(id=uid, revision=rev, branch="", role=role, changed=False)
                    for uid, rev, role in refs]))
    return result


def _previous(db, args):
    latest = _latest(db, args)
    return json.loads(latest["archives"]) if latest else _legacy(db, args)


def _choose(db, queue):
    for who in db.execute("SELECT project,owner FROM astra_delegation"):
        who = tuple(who)
        scope = _scope(db, who, queue)
        if not scope or not (day := _day(db, who, scope)):
            continue
        run = (*who, scope[1], day)
        scan = _current(db, run)
        if scan and scan["state"] != "queued":
            if scan["state"] not in ("error", "stale") or scan["failures"] >= 3:
                continue
            if time.time() - scan["updated"] < 90 * scan["failures"]:
                continue
        return who, scope, run, scan


def _prepare(db, queue, who, scope, run, scan):
    if not scan or scan["state"] == "stale":
        notes, count, exclusions = inventory.collect(db, who, queue, scope[2])
        pages = list(brain.pages(notes))
        scan = dict(scan=new_id(), cursor=0, manifest=brain.encode(pages), scanned=count,
                    eligible=len(notes), excluded=brain.encode(exclusions),
                    failures=scan["failures"] if scan else 0)
    else:
        pages = json.loads(scan["manifest"])
        notes = None
    part = scan["cursor"]
    merging = part == len(pages)
    listings = [item for page in pages for item in page]
    if not listings:
        return scan, None, {}, []
    wanted = listings if merging else pages[part]
    if notes is None:
        notes, _, _ = inventory.collect(db, who, queue, scope[2], only={(u, r) for u, r, _ in wanted})
    lookup = {(n["id"], n["revision"], n["seal"]): n for n in notes}
    if any(tuple(key) not in lookup for key in wanted):
        return scan, "stale", {}, []
    offset = 0 if merging else sum(map(len, pages[:part]))
    rows = {f"s{i}": lookup[tuple(key)] for i, key in enumerate(wanted, offset)}
    if not merging:
        return scan, brain.message("read", rows), rows, []
    proposals = []
    for raw, in db.execute("""SELECT result FROM astra_project_steps
            WHERE scan=? AND state='ok' AND phase='read' ORDER BY part""", (scan["scan"],)):
        proposals.extend(json.loads(raw))
    previous = brain.continuity(_previous(db, run[:3]), rows)
    return scan, brain.message("merge", rows, proposals, previous), rows, previous


def _invoke(model, message, rows, *, validate=brain.validate):
    started = time.monotonic()
    usage, actual, votes, reason = {}, None, None, "invalid"
    try:
        reply = agent_models.complete("astra", model, message)
        usage, actual = reply.usage, reply.actual
        if actual in agent_models.versions(model.model):
            with local_scan():
                votes = validate(reply.item, rows)
            reason = None
        else:
            reason = "mismatch"
    except agent_models.CallError as exc:
        usage, actual, reason = exc.usage, exc.actual, exc.code
    except Exception:
        # Never log a raw model reply or evidence.
        pass
    return votes, usage, actual, reason, int((time.monotonic() - started) * 1000)


def recover(db):
    # A call with an unknown outcome must not be replayed on restart.
    db.execute("UPDATE astra_project_steps SET state='interrupted' WHERE state='running'")
    db.execute("UPDATE astra_project_scans SET state='interrupted' WHERE state='running'")


def tick(queue):
    if time.monotonic() < getattr(queue, "_projects_poll", 0):
        return False
    queue._projects_poll = time.monotonic() + 60
    with queue.store.db() as db:
        version = db.execute("PRAGMA data_version").fetchone()[0]
        db.execute("BEGIN")
        chosen = _choose(db, queue)
        if not chosen:
            return False
        who, scope, run, original = chosen
        with local_scan():
            scan, message, rows, previous = _prepare(db, queue, *chosen)
        model, job = scope[0], new_id()
        uid, part = scan["scan"], scan["cursor"]

        def valid(conn):
            return _scope(conn, who, queue) == scope and _day(conn, who, scope) == run[-1]

        db.commit()
        db.execute("BEGIN IMMEDIATE")
        if (queue.stop.is_set() or db.execute("PRAGMA data_version").fetchone()[0] != version
                or not valid(db) or _current(db, run) != original):
            queue._projects_poll = time.monotonic() + 3
            return False
        if original is None or original["scan"] != uid:
            db.execute("""INSERT OR REPLACE INTO astra_project_scans
                (project,owner,grant_id,day,scan,state,scanned,eligible,excluded,manifest,failures,updated)
                VALUES(?,?,?,?,?,'queued',?,?,?,?,?,?)""", (*run, uid, scan["scanned"], scan["eligible"],
                scan["excluded"], scan["manifest"], scan["failures"], int(time.time())))
        if message == "stale":
            db.execute("""UPDATE astra_project_scans SET state='stale',failures=failures+1,updated=?
                       WHERE scan=?""", (int(time.time()), uid))
            return True
        if not message:
            db.execute("UPDATE astra_project_scans SET state='done' WHERE scan=?", (uid,))
            return True
        phase = message["project_phase"]
        try:
            agent_policy.admit(db, who, job, "astra", model.model, message, destination=model)
        except agent_ledger.BudgetExceeded:
            db.execute("UPDATE astra_project_scans SET state='budget' WHERE scan=?", (uid,))
            return True
        db.execute("UPDATE astra_project_scans SET state='running',updated=? WHERE scan=?", (int(time.time()), uid))
        db.execute("""INSERT INTO astra_project_steps(job,scan,part,phase,count,state)
                    VALUES(?,?,?,?,?,'running')""", (job, uid, part, phase, len(rows)))

    votes, usage, actual, reason, elapsed = _invoke(model, message, rows)
    with queue.store.db(True) as db:
        ok = votes is not None
        agent_policy.finish(db, who, job, "astra", "ok" if ok else "error", usage, elapsed, actual, reason)
        current = _current(db, run)
        if not current or current["scan"] != uid or current["state"] != "running":
            return True
        state, archives, count = "error", [], 0
        if not valid(db):
            state = "stale"
        elif ok and phase == "read":
            state, count = "queued", len(rows)
        elif ok and current["analyzed"] == current["eligible"] == len(rows):
            state = "done"
            archives = brain.resolve(votes, rows, previous)
        passed = state in ("done", "queued")
        db.execute("UPDATE astra_project_steps SET state=?,result=? WHERE job=?",
                   ("ok" if passed else state, brain.encode(votes if state == "queued" else []), job))
        db.execute("""UPDATE astra_project_scans SET state=?,cursor=cursor+?,analyzed=analyzed+?,
                   archives=?,updated=?,failures=failures+? WHERE scan=?""",
                   (state, int(passed), count, brain.encode(archives), int(time.time()), int(not passed), uid))
        if state == "done":
            queue._hierarchy_poll = 0
            db.execute("UPDATE astra_project_steps SET result='[]' WHERE scan=?", (uid,))
    queue._projects_poll = 0
    return True


def present(db, who, queue, data):
    """Project from the last complete daily decision, even if today's pass failed."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='astra_project_scans'").fetchone():
        return
    scope = _scope(db, who, queue)
    if not scope:
        return
    args = (*who, scope[1])
    current = _current(db, (*args, _day(db, who, scope)))
    latest = _latest(db, args)
    status = current["state"] if current else "waiting"
    status = {"queued": "running", "stale": "error"}.get(status, status)
    data["auto_status"] = dict(hour=scope[-1], state=status, origin="global",
                               day=latest["day"] if latest else None,
                               scanned=current["scanned"] if current else 0,
                               eligible=current["eligible"] if current else 0,
                               analyzed=current["analyzed"] if current else 0,
                               excluded=current["scanned"]-current["eligible"] if current else 0)
    import astra_hierarchy
    with local_scan():
        projects = json.loads(latest["archives"]) if latest else _legacy(db, args)
        data["auto_projects"] = visible_projects(db, who, queue, projects)
        astra_hierarchy.present(db, args, latest, data)


def visible_projects(db, who, queue, projects, *, materials=None):
    result = []
    refs = {(r["id"], r["revision"]) for p in projects for r in p["refs"]}
    previews = {}
    live = inventory.visible(db, who, queue, refs, previews=previews, materials=materials)
    for p in projects:
        if not brain.safe_name(p["name"]):
            continue
        valid = []
        for ref in p["refs"]:
            key = ref["id"], ref["revision"]
            if key in live:
                valid.append(dict(ref, preview=previews[key]) if key in previews else ref)
        if len(valid) >= 2:
            item = dict(identity=p["identity"], name=p["name"], branch=p["branch"], refs=valid)
            if p.get("previous_name") and brain.safe_name(p["previous_name"]):
                item["previous_name"] = p["previous_name"]
            result.append(item)
    return result
