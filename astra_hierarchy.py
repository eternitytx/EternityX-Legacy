"""One owner-scoped hierarchy pass per completed project scan.

No grouping decision changes archives, source permissions, retrieval or milestones.
The register's job ledger handles restarts, revocations and scan deletion.
"""
import json
import time

import agent_ledger
import agent_policy
import astra_register as register
import project_hierarchy as protocol
from file_guard import local_scan
from memory import new_id
from project_reasoning import encode, safe_name


def _attempt(db, scan):
    return db.execute("""SELECT s.job,s.state,s.part,strftime('%s',d.started) AS started
        FROM astra_project_steps s LEFT JOIN agent_dispatch d ON d.job=s.job AND d.provider='astra'
        WHERE s.scan=? AND s.phase='hierarchy' ORDER BY s.rowid DESC LIMIT 1""", (scan,)).fetchone()


def _choose(db, queue):
    for project, owner in db.execute("SELECT project,owner FROM astra_delegation"):
        who = project, owner
        scope = register._scope(db, who, queue)
        if not scope:
            continue
        latest = register._latest(db, (*who, scope[1]))
        if not latest:
            continue
        last = _attempt(db, latest["scan"])
        # Retry a settled failure only. An interrupted transport is ambiguous.
        if last and (last["state"] != "error" or last["part"] >= 3
                     or time.time() - int(last["started"] or 0) < 90 * last["part"]):
            continue
        return who, scope, latest, last


def _families(db, args, projects):
    """Recheck every edge at read time, including when retaining yesterday's map."""
    row = db.execute("""SELECT t.result FROM astra_project_scans s
        JOIN astra_project_steps t ON t.scan=s.scan
        WHERE s.project=? AND s.owner=? AND s.grant_id=? AND s.state='done'
          AND t.phase='hierarchy' AND t.state='ok' ORDER BY s.day DESC,t.rowid DESC LIMIT 1""",
                     args).fetchone()
    if not row:
        return []
    by_id = {p["identity"]: p for p in projects}
    names = {(p["branch"], p["name"].casefold()) for p in projects}
    result = []
    for family in json.loads(row[0]):
        branch, parent = family["branch"], family["parent"]
        if parent:
            if parent not in by_id or by_id[parent]["branch"] != branch:
                continue
            name = by_id[parent]["name"]
        else:
            name = safe_name(family["name"])
            if not name or (branch, name.casefold()) in names:
                continue
        children = []
        for child in family["children"]:
            p = by_id.get(child["identity"])
            if not p or p["branch"] != branch:
                continue
            live = {(r["id"], r["revision"]) for r in p["refs"]}
            evidence = [r for r in child["evidence"] if (r["id"], r["revision"]) in live]
            if evidence:
                children.append(dict(identity=child["identity"], evidence=evidence))
        if len(children) >= (1 if parent else 2):
            result.append(dict(name=name, branch=branch, parent=parent, children=children))
    return result


def present(db, args, latest, data):
    attempt = _attempt(db, latest["scan"]) if latest else None
    state = attempt["state"] if attempt else "waiting"
    data["auto_status"]["hierarchy"] = "done" if state == "ok" else state
    data["auto_families"] = _families(db, args, data["auto_projects"])


def tick(queue):
    if time.monotonic() < getattr(queue, "_hierarchy_poll", 0):
        return False
    queue._hierarchy_poll = time.monotonic() + 75
    with queue.store.db() as db:
        version = db.execute("PRAGMA data_version").fetchone()[0]
        db.execute("BEGIN")
        chosen = _choose(db, queue)
        if not chosen:
            return False
        who, scope, latest, last = chosen
        args = (*who, scope[1])
        scan, model, job = latest["scan"], scope[0], new_id()
        part = last["part"] + 1 if last else 1
        with local_scan():
            notes = {}
            projects = register.visible_projects(db, who, queue, json.loads(latest["archives"]), materials=notes)
            previous = _families(db, args, projects)
            message = protocol.message(projects, notes, previous) if len(projects) >= 2 else None

        def current(conn):
            return (register._scope(conn, who, queue) == scope
                    and register._latest(conn, args) == latest)

        # Acquire a short write lock only after reading and anonymising the dossier.
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        if (queue.stop.is_set() or db.execute("PRAGMA data_version").fetchone()[0] != version
                or not current(db) or _attempt(db, scan) != last):
            queue._hierarchy_poll = time.monotonic() + 3
            return False
        state = "ok"
        if message:
            try:
                agent_policy.admit(db, who, job, "astra", model.model, message, destination=model)
                state = "running"
            except agent_ledger.BudgetExceeded:
                state = "budget"
        db.execute("""INSERT INTO astra_project_steps(job,scan,part,phase,count,state)
                    VALUES(?,?,?,'hierarchy',?,?)""", (job, scan, part, len(projects), state))
    queue._hierarchy_poll = 0
    if state != "running":
        return True

    def resolve(item, rows):
        return protocol.resolve(item, projects, rows)

    families, usage, actual, reason, elapsed = register._invoke(model, message, notes, validate=resolve)
    with queue.store.db(True) as db:
        ok = families is not None
        agent_policy.finish(db, who, job, "astra", "ok" if ok else "error", usage, elapsed, actual, reason)
        status = "ok" if ok else "error"
        if not current(db):
            status, families = "stale", []
        db.execute("""UPDATE astra_project_steps SET state=?,result=?
                      WHERE job=? AND scan=? AND state='running'""",
                   (status, encode(families or []), job, scan))
    return True
