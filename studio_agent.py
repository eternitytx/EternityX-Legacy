"""Studio-only curator commands. Permissions and all referenced revisions are checked on use."""

from contextlib import asynccontextmanager
import json
from typing import Annotated, Literal

from fastapi import Body, Depends, HTTPException
from pydantic import Field

from agent_queue import Queue, authorized, submit, watching
import agent_models as models
import agent_links as links
import agent_plans as plans
import agent_policy as policy
import agent_tools as tools
from memory import stamp

Identifier = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class NoteRef(tools.Strict):
    id: Identifier
    revision: int = Field(ge=1, le=2**63 - 1)


class Selection(tools.Strict):
    notes: list[NoteRef] = Field(min_length=1, max_length=8)
    goal: Literal["organize", "progress", "preferences", "question", "relations", "audit"] = "organize"
    question: str = Field(default="", max_length=400)


class Preview(Selection):
    op: Literal["preview"]
    mode: Literal["flash", "astra", "progressive"] = "astra"


class Start(Selection):
    op: Literal["run"]
    request_id: Identifier
    mode: Literal["local", "flash", "astra", "progressive"] = "local"
    fingerprint: str = Field(default="", max_length=64)
    consent: bool = False


class ListJobs(tools.Strict):
    op: Literal["list"]
    offset: int = Field(default=0, ge=0, le=10**8)


class Watch(tools.Strict):
    op: Literal["watch"]
    enabled: bool


class Job(tools.Strict):
    op: Literal["get", "cancel"]
    id: Identifier


class Action(tools.Strict):
    op: Literal["apply", "undo", "link"]
    id: Identifier
    slot: int = Field(ge=0, lt=16)


Command = Annotated[
    ListJobs
    | Preview
    | Start
    | Watch
    | Job
    | Action
    | policy.Overview
    | policy.Update
    | policy.Private
    | plans.Plan
    | plans.Disable,
    Body(discriminator="op"),
]


def require(ok):
    if not ok:
        raise HTTPException(409, "记录、建议或处理状态已变化，请刷新后重新核对。")


def check_refine(store, actor, request):
    """Bind edited text to its saved source and recheck after the external call.

    Older clients supply only text. For those, an exact body match can enforce
    current restrictions, but there is no provenance for free-form rewrites.
    """
    identity = actor["project"], actor["user"]
    source = request.source
    blocked = "记录仅限本地，无法发送给模型。"
    if tools.restricted_metadata(request.title, request.topic, request.branch, request.evidence):
        raise PermissionError(blocked)
    with store.db() as db:
        db.execute("BEGIN")
        if not authorized(db, identity, actor["id"]):
            raise PermissionError("私人管理凭证无效")
        matched = source is None
        for note in db.execute(
            """SELECT n.id,n.revision,n.status,n.title,n.body,p.payload,
                      EXISTS(SELECT 1 FROM agent_private g WHERE g.note=n.id AND
                             g.project=n.project AND g.owner=n.owner) AS guarded
               FROM notes n LEFT JOIN project_records p ON p.note=n.id AND p.revision=n.revision
               WHERE n.project=? AND n.owner=? AND (n.id=? OR n.body=?)""",
            (*identity, source.id if source else None, request.text.strip()),
        ):
            if source and note["id"] == source.id:
                require(note["revision"] == source.revision and note["status"] in ("active", "draft"))
                matched = True
            record = json.loads(note["payload"]) if note["payload"] else {}
            if note["guarded"] or tools.restricted_metadata(note["title"], note["body"], *record.values()):
                raise PermissionError(blocked)
        require(matched)


def summary(job):
    return {
        **{k: job[k] for k in ("id", "mode", "goal", "state", "error", "created", "updated")},
        "count": len(json.loads(job["refs"])),
        "model": {"astra": tools.ASTRA, "flash": tools.FLASH}.get(job["mode"]),
    }


def history(db, identity, offset, providers):
    jobs = db.execute(
        """SELECT id,mode,goal,state,error,created,updated,refs FROM agent_jobs
           WHERE project=? AND owner=? ORDER BY created DESC,rowid DESC LIMIT 13 OFFSET ?""",
        (*identity, offset),
    ).fetchall()
    items = []
    for job in jobs[:12]:
        item = summary(job)
        try:
            (first,) = tools.load(db, identity, json.loads(job["refs"])[:1])
            item["title"] = first["title"]
        except tools.Obsolete:
            pass
        items.append(item)
    return {
        "watch": watching(db, identity),
        "assistant": providers["astra"].describe() if "astra" in providers else None,
        "providers": models.describe(providers),
        "budgets": policy.summary(db, identity),
        "local_only": [
            r[0]
            for r in db.execute("SELECT note FROM agent_private WHERE project=? AND owner=?", identity)
        ],
        "items": items,
        "more": len(jobs) > 12,
    }


def change_list(db, identity, job):
    items = []
    for c in db.execute("SELECT * FROM agent_changes WHERE job=? ORDER BY slot", (job["id"],)):
        target = db.execute(
            "SELECT revision,status FROM notes WHERE project=? AND owner=? AND scope='private' AND id=?",
            (*identity, c["note"]),
        ).fetchone()
        reversible = (
            not c["undone"]
            and target is not None
            and target["revision"] == c["revision"]
            and target["status"] == ("draft" if c["action"] == "draft" else "archived")
        )
        items.append(
            dict(
                slot=c["slot"],
                note=c["note"],
                action=c["action"],
                applied=c["applied"],
                reverted=c["reverted"],
                can_undo=reversible,
                revision=c["undone"] or c["revision"],
            )
        )
    items.extend(dict(c, action="link") for c in links.changes(db, identity, job))
    return items


def sources(db, identity, job, changes):
    refs = json.loads(job["refs"])
    linked = {c["note"]: c["revision"] for c in changes if c["action"] == "link"}
    by_note = {c["note"]: c for c in changes if c["action"] == "archive"}
    notes = []
    for uid, rev in refs:
        if uid not in by_note:
            notes.extend(tools.load(db, identity, [(uid, linked.get(uid, rev))]))
            continue
        c = by_note[uid]
        n = db.execute(
            """SELECT id,revision,title,body,client,kind,status,updated FROM notes
               WHERE project=? AND owner=? AND id=? AND revision=? AND status=? AND scope='private'""",
            (*identity, uid, c["revision"], "draft" if c["reverted"] else "archived"),
        ).fetchone()
        if not n or tools.protected(n["title"] + "\n" + n["body"]):
            raise tools.Obsolete
        notes.append(dict(n, record=None))
    return notes


def describe_note(n):
    item = {k: n[k] for k in ("id", "title", "body", "status", "kind", "revision", "client")}
    if n["record"]:
        item.update(topic=n["record"]["topic"], branch=n["record"]["branch"], stage=n["record"]["stage"])
    return item


def detail(db, identity, job):
    out = summary(job)
    out["steps"] = policy.steps(db, identity, job["id"])
    if job["result"]:
        out["usage"] = json.loads(job["result"]).get("usage", {})
        out["route"] = json.loads(job["result"]).get("route", {})
    changes = change_list(db, identity, job)
    out["changes"] = changes
    if job["state"] != "ready":
        return out
    result = json.loads(job["result"])
    try:
        current = sources(db, identity, job, changes)
        for slot, item in enumerate(result["findings"]):
            if "target" in item:
                (other,) = tools.load(db, identity, [item["target"]])
                if other["status"] != "active":
                    raise tools.Obsolete
                item["target"] = describe_note(other)
                if item["rule"] == "related":
                    item["linkable"] = links.linkable(db, identity, job, slot)
        return dict(out, notes=[describe_note(n) for n in current], **result)
    except tools.Obsolete:
        return dict(out, state="stale")


def save_candidate(db, store, actor, selection, proposal):
    # Only the server can construct a candidate. A model cannot choose its owner or visibility.
    source = selection[proposal["evidence"][0]["source"] - 1]
    meta = source["record"]
    payload = dict(
        title=proposal["title"],
        body=proposal["body"],
        kind=proposal["kind"],
        status="draft",
        scope="private",
    )
    if meta:
        payload["record"] = dict(
            topic=meta["topic"],
            branch=meta["branch"],
            stage="unknown",
            certainty="reported",
            evidence="",
        )
    identity = actor["project"], actor["user"]
    cond, args = tools.candidates(db, identity, meta, drafts=True)
    wanted = tools.comparable(proposal["body"])
    if any(
        tools.comparable(r[0]) == wanted
        for r in db.execute("SELECT n.body FROM notes n WHERE " + cond, args)
    ):
        raise HTTPException(409, "已有同内容的记忆或草稿，未重复保存。")
    # Preserve the authenticated Studio identity for the writer check.
    # The job receipt already identifies the draft as a derived proposal.
    saved = store.save(actor, payload, transaction=db)
    if any(
        db.execute(
            "SELECT 1 FROM agent_private WHERE project=? AND owner=? AND note=?",
            (*identity, selection[e["source"] - 1]["id"]),
        ).fetchone()
        for e in proposal["evidence"]
    ):
        db.execute("INSERT OR IGNORE INTO agent_private VALUES(?,?,?)", (*identity, saved["id"]))
    return saved


def change_status(db, store, actor, uid, revision, before, after):
    n = db.execute(
        """SELECT * FROM notes WHERE id=? AND revision=? AND project=? AND owner=?
           AND scope='private' AND status=?""",
        (uid, revision, actor["project"], actor["user"], before),
    ).fetchone()
    require(n is not None)
    data = {k: n[k] for k in ("id", "revision", "title", "body", "kind", "scope")}
    data.update(status=after, related=json.loads(n["related"]))
    meta = tools.record_for(db, n)
    if meta:
        data["record"] = meta
    return store.save(actor, data, transaction=db)


def change(db, store, actor, job, cmd):
    identity = actor["project"], actor["user"]
    key = job["id"], cmd.slot
    existing = db.execute("SELECT * FROM agent_changes WHERE job=? AND slot=?", key).fetchone()
    require(job["state"] == "ready")
    if cmd.op == "undo":
        require(existing and not existing["undone"])
        states = ("draft", "archived") if existing["action"] == "draft" else ("archived", "draft")
        saved = change_status(db, store, actor, existing["note"], existing["revision"], *states)
        db.execute(
            "UPDATE agent_changes SET undone=?,reverted=? WHERE job=? AND slot=?",
            (saved["revision"], stamp(), *key),
        )
        return
    require(not existing)
    entries = json.loads(job["result"])["findings"]
    require(cmd.slot < len(entries))
    item = entries[cmd.slot]
    selected = sources(db, identity, job, change_list(db, identity, job))
    if item["op"] == "draft":
        saved = save_candidate(db, store, actor, selected, item["proposal"])
    elif item["op"] == "archive":
        source = selected[item["source"] - 1]
        (other,) = tools.load(db, identity, [item["target"]])
        require(
            source["status"] == "draft"
            and other["status"] == "active"
            and not source["record"]
            and not other["record"]
            and source["kind"] == other["kind"]
            and source["body"].strip() == other["body"].strip()
        )
        saved = change_status(db, store, actor, source["id"], source["revision"], "draft", "archived")
    else:
        raise HTTPException(409, "这条建议只供核对。")
    db.execute(
        "INSERT INTO agent_changes(job,slot,action,note,revision,applied) VALUES(?,?,?,?,?,?)",
        (*key, item["op"], saved["id"], saved["revision"], stamp()),
    )


def handle(queue, c, p):
    identity = c["project"], c["user"]
    write = p.op not in ("list", "get", "preview", "overview", "plan_preview")
    try:
        with queue.store.db(write) as db:
            if not write:
                db.execute("BEGIN")
            if c["access"] != "studio" or not c["private"] or not authorized(db, identity, c["id"]):
                raise PermissionError("需要本人的 Studio 私人权限。")
            providers = queue.providers_for(identity)
            if p.op == "list":
                return history(db, identity, p.offset, providers)
            if p.op in ("settings", "overview", "private"):
                if p.op == "settings":
                    policy.update(db, identity, p)
                if p.op == "private":
                    policy.protect(db, identity, p)
                return dict(
                    policy.overview(db, identity, providers),
                    plans=plans.overview(db, identity, providers),
                    watch=watching(db, identity),
                    config_error=queue.config_error,
                    worker=queue.status(db, identity),
                )
            if p.op in ("plan_preview", "plan_enable", "plan_disable"):
                return plans.configure(db, identity, p, providers)
            if p.op == "watch":
                if p.enabled:
                    db.execute("INSERT OR IGNORE INTO agent_watch VALUES(?,?,?)", (*identity, stamp()))
                else:
                    db.execute("DELETE FROM agent_watch WHERE project=? AND owner=?", identity)
                    db.execute(
                        """UPDATE agent_jobs SET state='cancelled',updated=? WHERE project=? AND owner=?
                           AND mode='watch' AND state IN ('queued','checking')""",
                        (stamp(), *identity),
                    )
                return {"watch": watching(db, identity)}
            if p.op in ("preview", "run"):
                return submit(db, c, p, queue)
            select = "SELECT * FROM agent_jobs WHERE project=? AND owner=? AND id=?"
            job = db.execute(select, (*identity, p.id)).fetchone()
            if not job:
                raise HTTPException(404, "找不到这项任务。")
            if p.op == "cancel":
                db.execute(
                    """UPDATE agent_jobs SET state='cancelled',updated=? WHERE id=?
                       AND state IN ('queued','checking','thinking','verifying')""",
                    (stamp(), p.id),
                )
                job = db.execute(select, (*identity, p.id)).fetchone()
                queue.questions.pop(p.id, None)
            if p.op == "link":
                links.link(db, queue.store, c, job, p.slot)
            elif (
                p.op == "undo"
                and db.execute(
                    "SELECT 1 FROM agent_links WHERE job=? AND slot=?", (p.id, p.slot)
                ).fetchone()
            ):
                links.undo(db, queue.store, c, job, p.slot)
            elif p.op in ("apply", "undo"):
                change(db, queue.store, c, job, p)
            return detail(db, identity, job)
    except tools.Obsolete:
        raise HTTPException(409, "记录已改变或不适合处理，请刷新后重新选择。") from None


def mount(app, store, admin, assistant, *, providers=None):
    queue = Queue(store, assistant, providers=providers)
    queue.mount_archive()
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(server):
        async with original(server) as state, queue.running():
            yield state

    app.router.lifespan_context = lifespan

    @app.post("/v1/studio/agent")
    def command(p: Command, c=Depends(admin)):
        result = handle(queue, c, p)
        if p.op == "run":
            queue.wake[p.mode in models.PATHS].set()
        return result

    return queue
