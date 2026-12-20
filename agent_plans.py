"""Opt-in maintenance inside the running service. No OS scheduler or catch-up export."""

from datetime import datetime, timedelta
import json
import time
from typing import Literal

from pydantic import Field

import agent_models as models
import agent_policy as policy
import agent_tools as tools
from memory import digest, new_id, stamp

# The plan must be explicitly granted to a particular writer credential, never its label.
SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_plans(
    id TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL,
    kind TEXT NOT NULL, client TEXT NOT NULL, mode TEXT NOT NULL,
    minutes INTEGER NOT NULL, binding TEXT NOT NULL, created TEXT NOT NULL,
    due INTEGER NOT NULL, skipped INTEGER NOT NULL DEFAULT 0, runs INTEGER NOT NULL DEFAULT 0,
    UNIQUE(project,owner,kind,client)
);
CREATE TABLE IF NOT EXISTS agent_inbox(
    plan TEXT NOT NULL, note TEXT NOT NULL, revision INTEGER NOT NULL,
    PRIMARY KEY(plan,note)
);
CREATE TABLE IF NOT EXISTS agent_origins(job TEXT PRIMARY KEY, plan TEXT NOT NULL, kind TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS agent_unsubscribe AFTER DELETE ON agent_plans
BEGIN
    DELETE FROM agent_inbox WHERE plan=OLD.id;
    UPDATE agent_jobs SET state='cancelled',updated=strftime('%Y-%m-%dT%H:%M:%f+00:00','now')
      WHERE id IN (SELECT job FROM agent_origins WHERE plan=OLD.id)
        AND state IN ('queued','checking','thinking','verifying');
END;
CREATE TRIGGER IF NOT EXISTS agent_unlink_client AFTER DELETE ON clients
BEGIN
    DELETE FROM agent_plans WHERE client=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS agent_unlink_member AFTER DELETE ON members
BEGIN
    DELETE FROM agent_plans WHERE project=OLD.project AND owner=OLD.user;
END;
CREATE TRIGGER IF NOT EXISTS agent_origin_removed AFTER DELETE ON agent_jobs
BEGIN
    DELETE FROM agent_origins WHERE job=OLD.id;
END;
"""
GOALS = {"incremental": "organize", "projects": "progress", "deep": "audit", "weekly": "relations"}
DEFAULTS = {"incremental": 15, "projects": 60, "deep": 1440, "weekly": 10080}


class Plan(tools.Strict):
    op: Literal["plan_preview", "plan_enable"]
    kind: Literal["incremental", "projects", "deep", "weekly"]
    client: str = Field(pattern="^[a-f0-9]{32}$")
    mode: Literal["local", "flash", "astra", "progressive"]
    minutes: Literal[15, 30, 60, 120, 360, 720, 1440, 10080]
    fingerprint: str = Field(default="", max_length=64)
    consent: bool = False


class Disable(tools.Strict):
    op: Literal["plan_disable"]
    id: str = Field(pattern="^[a-f0-9]{32}$")


def next_due(minutes, now):
    start = datetime.fromtimestamp(now, policy.SHANGHAI)
    if minutes < 1440:
        return int(now) + minutes * 60
    at = start.replace(hour=2, minute=0, second=0, microsecond=0)
    if minutes == 10080:
        at += timedelta(days=(-at.weekday()) % 7)
    if at <= start:
        at += timedelta(minutes=minutes)
    return int(at.timestamp())


def writer(db, identity, uid):
    return db.execute(
        """SELECT id,client FROM clients WHERE project=? AND user=? AND id=?
           AND private=1 AND access='write' AND (expires=0 OR expires>?)""",
        (*identity, uid, time.time()),
    ).fetchone()


def grant(identity, plan, providers):
    mode = plan["mode"]
    targets = [] if mode == "local" else models.selection(providers, mode)
    return digest(
        json.dumps(
            [
                "future-writer-private-v1",
                identity,
                plan["kind"],
                plan["client"],
                mode,
                plan["minutes"],
                [[key, m.url, m.model, str(m.key_path)] for key, m in targets],
                tools.PROMPT + tools.GOALS[GOALS[plan["kind"]]],
            ],
            ensure_ascii=False,
        )
    )


def configure(db, identity, cmd, providers):
    if cmd.op == "plan_disable":
        db.execute("DELETE FROM agent_plans WHERE project=? AND owner=? AND id=?", (*identity, cmd.id))
        return {"disabled": True}
    client = writer(db, identity, cmd.client)
    if not client:
        raise PermissionError("请选择本人有效且获准读写私人记忆的客户端。")
    binding = grant(identity, cmd.model_dump(), providers)
    if cmd.op == "plan_preview":
        return dict(
            fingerprint=binding,
            client=client["client"],
            next_due=next_due(cmd.minutes, time.time()),
            providers=[dict(key=k, **providers[k].describe()) for k in models.PATHS.get(cmd.mode, ())],
            goal=tools.GOALS[GOALS[cmd.kind]],
        )
    if not cmd.consent or cmd.fingerprint != binding:
        raise PermissionError("请核对范围后单独授权这项后台任务。")
    prior = db.execute(
        "SELECT id,binding FROM agent_plans WHERE project=? AND owner=? AND kind=? AND client=?",
        (*identity, cmd.kind, cmd.client),
    ).fetchone()
    if prior:
        if prior["binding"] != binding:
            raise ValueError("此客户端已有同类任务。更改前请先停止旧任务。")
        return {"id": prior["id"]}
    uid = new_id()
    db.execute(
        """INSERT INTO agent_plans(id,project,owner,kind,client,mode,minutes,binding,created,due)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            uid,
            *identity,
            cmd.kind,
            cmd.client,
            cmd.mode,
            cmd.minutes,
            binding,
            stamp(),
            next_due(cmd.minutes, time.time()),
        ),
    )
    return {"id": uid}


def valid(db, identity, plan, providers):
    import automation_policy

    # Keep the old configuration visible but never consume it alongside the
    # revision stream. This check also guards jobs already claimed by Queue.
    if (automation_policy.mode(db, identity) != "legacy" or not writer(db, identity, plan["client"])
            or not automation_policy.allows(db, identity, "maintain", client=plan["client"])
            or any(not automation_policy.allows(db, identity, "cloud", client=plan["client"], provider=k)
                   for k in models.PATHS.get(plan["mode"], ()))):
        return False
    try:
        return plan["binding"] == grant(identity, plan, providers)
    except ValueError:
        return False


def overview(db, identity, providers):
    out = []
    for row in db.execute(
        """SELECT p.*, (SELECT count(*) FROM agent_inbox WHERE plan=p.id) pending
           FROM agent_plans p WHERE project=? AND owner=? ORDER BY created""",
        identity,
    ):
        item = {
            k: row[k]
            for k in (
                "id",
                "kind",
                "client",
                "mode",
                "minutes",
                "created",
                "due",
                "skipped",
                "runs",
                "pending",
            )
        }
        item["authorized"] = valid(db, identity, row, providers)
        out.append(item)
    return out


def current(db, identity, job, providers):
    row = db.execute(
        """SELECT p.* FROM agent_origins o JOIN agent_plans p ON p.id=o.plan
           WHERE o.job=? AND p.project=? AND p.owner=? AND p.mode=?""",
        (job["id"], *identity, job["mode"]),
    ).fetchone()
    return bool(row and valid(db, identity, row, providers))


def process(db, plan, providers, now):
    """One bounded page per tick. Overdue windows are coalesced; no historical scan."""
    identity = (plan["project"], plan["owner"])
    due = next_due(plan["minutes"], now)
    if not valid(db, identity, plan, providers):
        db.execute("UPDATE agent_plans SET due=? WHERE id=?", (due, plan["id"]))
        return []
    goal = GOALS[plan["kind"]]
    batches, skipped = {}, 0
    for ref in db.execute(
        "SELECT note,revision FROM agent_inbox WHERE plan=? ORDER BY rowid LIMIT 32", (plan["id"],)
    ).fetchall():
        db.execute("DELETE FROM agent_inbox WHERE plan=? AND note=?", (plan["id"], ref[0]))
        try:
            (note,) = tools.load(db, identity, [ref])
            if (plan["kind"] == "projects" and not note["record"]) or tools.sensitive(
                note["title"] + "\n" + note["body"]
            ):
                raise tools.Obsolete
            policy.ensure_allowed(db, identity, [note])
            group = tools.group(note["record"])
            batch = batches.setdefault(group, [[]])[-1]
            if plan["mode"] != "local":
                models.preview([note], goal, plan["mode"], providers)
            if len(batch) == 8 or (
                batch
                and sum(
                    len(json.dumps(dict(title=r["title"], body=r["body"]), ensure_ascii=False)) + 30
                    for r in [*batch, note]
                )
                > 1980
            ):
                batch = []
                batches[group].append(batch)
            batch.append(note)
        except (tools.Obsolete, ValueError, PermissionError):
            skipped += 1
    jobs = []
    for group in batches.values():
        for notes in group:
            if not notes:
                continue
            uid, at = new_id(), stamp()
            binding = (
                ""
                if plan["mode"] == "local"
                else models.preview(notes, goal, plan["mode"], providers)["fingerprint"]
            )
            db.execute(
                """INSERT INTO agent_jobs(id,project,owner,mode,goal,refs,binding,state,created,updated)
                   VALUES(?,?,?,?,?,?,?,'queued',?,?)""",
                (
                    uid,
                    *identity,
                    plan["mode"],
                    goal,
                    json.dumps([tools.ref(n) for n in notes]),
                    binding,
                    at,
                    at,
                ),
            )
            db.execute("INSERT INTO agent_origins VALUES(?,?,?)", (uid, plan["id"], plan["kind"]))
            jobs.append(uid)
    db.execute(
        "UPDATE agent_plans SET due=?,skipped=skipped+?,runs=runs+? WHERE id=?",
        (due, skipped, len(jobs), plan["id"]),
    )
    return jobs


def tick(store, providers_for, now=None):
    import automation_policy

    now = time.time() if now is None else now
    with store.db() as db:
        if not db.execute(f"SELECT 1 FROM agent_plans WHERE due<=? {automation_policy.hold.READY} LIMIT 1", (now,)).fetchone():
            return False
    scheduled = False
    with store.db(True) as db:
        for plan in db.execute(
            f"SELECT * FROM agent_plans WHERE due<=? {automation_policy.hold.READY} ORDER BY due,id LIMIT 4", (now,)
        ).fetchall():
            providers = providers_for((plan["project"], plan["owner"]))
            if process(db, plan, providers, now):
                scheduled = True
    return scheduled
