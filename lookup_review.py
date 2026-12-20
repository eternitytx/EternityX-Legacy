"""Daily Astra review of *counts* from consenting, paired reads with confirmed writes.

No question, excerpt, memory id, client label, hash, or model output text is included.
The only output is one of the locally justified, non-executable review priorities.
"""
from datetime import datetime, timezone
import json
import time

import agent_ledger
import agent_models
import agent_policy
import astra_daily
import automation_policy as policy
import lookup_policy
from memory import digest, new_id
import retrieval_feedback

SCHEMA = """
CREATE TABLE IF NOT EXISTS automation_lookup_reviews(
 project TEXT NOT NULL, owner TEXT NOT NULL, day TEXT NOT NULL, job TEXT NOT NULL UNIQUE,
 binding TEXT NOT NULL, state TEXT NOT NULL, counts TEXT NOT NULL, focus TEXT NOT NULL DEFAULT '',
 checked INTEGER NOT NULL,
 PRIMARY KEY(project,owner,day)
);
CREATE TABLE IF NOT EXISTS automation_lookup_checked(
 event TEXT PRIMARY KEY, call TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS lookup_checked_read ON automation_lookup_checked(call);
CREATE TRIGGER IF NOT EXISTS lookup_checked_forget AFTER DELETE ON automation_turns BEGIN
 DELETE FROM automation_lookup_checked WHERE call=OLD.call;
END;
CREATE TRIGGER IF NOT EXISTS lookup_review_forget AFTER DELETE ON members BEGIN
 DELETE FROM automation_lookup_reviews WHERE project=OLD.project AND owner=OLD.user;
END;
"""
_SYS = (
    "你是 Recall 的检索复盘员。仅根据新增的同轮读写汇总，在 choices 中选一个有统计依据的检查方向。"
    "returned 是有返回，非采纳。new 是新知识，不能视为漏召。prior_absent 只表示随后修订的旧版未返回，"
    "可能与本次任务无关。prior_returned 不等于误召。alias 表示有本人确认的项目简称。"
    "flash 或 astra 是窗口内全部配对深查实际调用，added 是补查新增候选，非正确率。"
    "scope 核对范围，revision 复查修订，alias 核对简称，rewrite 复查改写，latency 复查时限，coverage 核对知识缺口。"
    "不确定选 observe。返回 JSON 对象，只有 focus 字段。"
)


def _scope(db, queue, who):
    if not astra_daily.active(db, who, queue):
        return None
    scope, version = lookup_policy.scope(db, queue, who)
    if not scope["active"]:
        return None
    hold = policy.hold.state(db, who)
    return scope["active"], digest(json.dumps([version, policy.generation(db, who),
        astra_daily._setting(db, who)["version"], hold["version"] if hold else None]))


def _batch(db, queue, who, checked):
    """Freeze the eligible evidence at the schedule boundary. Never weigh an unconfirmed read."""
    scope = _scope(db, queue, who)
    if not scope:
        return
    clients, binding = scope
    generation = policy.generation(db, who)
    counts = dict(reads=0, returned=0, new=0, prior_absent=0, prior_returned=0, alias=0,
                  flash=0, astra=0, added=0, timeout=0)
    seen, events = set(), []
    rows = db.execute("""SELECT t.call,e.id,e.status,e.note,e.previous_revision,e.applied_revision,
                c.hits,json_extract(r.statistics,'$.confirmed_alias') alias
         FROM automation_turns t
         JOIN automation_lookup_grants g ON g.client=t.client AND g.project=t.project AND g.owner=t.owner
         JOIN calls c ON c.id=t.call AND c.project=t.project AND c.user=t.owner AND c.at>=g.granted
         JOIN retrieval_traces r ON r.call_id=c.id
         JOIN learn_events e ON e.client=t.client AND e.event IN (t.immediate,t.complete)
            AND e.channel=t.channel AND e.project=t.project AND e.owner=t.owner
         JOIN managed_capture m ON m.event=e.id AND m.generation=t.generation
         JOIN notes n ON n.id=e.note AND n.owner=e.owner AND n.project=e.project AND n.revision=e.applied_revision
         WHERE t.project=? AND t.owner=? AND t.generation=? AND t.received BETWEEN ? AND ?
            AND t.client IN (SELECT value FROM json_each(?)) AND e.updated<=?
            AND n.status='active' AND n.scope='private' AND e.origin='user' AND e.conflict=0
            AND e.status IN ('added','updated','merged') AND e.op IN ('confirm','remember','correct')
            AND NOT EXISTS(SELECT 1 FROM agent_private p WHERE p.note=e.note)
            AND NOT EXISTS(SELECT 1 FROM automation_lookup_checked v WHERE v.event=e.id)
         ORDER BY t.received,t.rowid,e.id""",
         (*who, generation, checked - retrieval_feedback.RETENTION, checked, json.dumps(clients),
          datetime.fromtimestamp(checked, timezone.utc).isoformat(timespec="milliseconds")))
    for row in rows:
        hits = json.loads(row["hits"])
        if row["call"] not in seen:
            seen.add(row["call"])
            counts["reads"] += 1
            counts["returned"] += bool(hits)
            counts["alias"] += bool(row["alias"])
        if row["previous_revision"]:
            found = any(h["id"] == row["note"] and h["revision"] == row["previous_revision"] for h in hits)
            counts["prior_returned" if found else "prior_absent"] += 1
        elif row["status"] == "added":
            counts["new"] += 1
        events.append((row["id"], row["call"]))
    if events:
        # Read-only turns can report latency and whether the plan brought back
        # additional references. They never become relevance labels.
        last = db.execute("SELECT max(checked) FROM automation_lookup_reviews WHERE project=? AND owner=?",
                          who).fetchone()[0] or 0
        counts.update(route_counts(db, who, clients, generation, last, checked))
        return binding, counts, events


def route_counts(db, who, clients, generation, last, checked):
    """Signed, authorized cloud routes only. Nothing here denotes relevance or adoption."""
    counts = dict(flash=0, astra=0, added=0, timeout=0)
    for provider, n, added, late in db.execute("""SELECT l.provider,count(*),
            sum(json_extract(r.statistics,'$.lookup.added')>0),
            sum(json_extract(r.statistics,'$.lookup.state')='timeout')
        FROM automation_turns t JOIN retrieval_traces r ON r.call_id=t.call
        JOIN calls c ON c.id=t.call AND c.project=t.project AND c.user=t.owner
        JOIN automation_lookup_grants g ON g.client=t.client AND g.project=t.project AND g.owner=t.owner
        JOIN agent_ledger l ON l.job=t.call AND l.project=t.project AND l.owner=t.owner
        WHERE t.project=? AND t.owner=? AND t.generation=? AND c.at>=g.granted
          AND t.client IN (SELECT value FROM json_each(?)) AND t.received BETWEEN ? AND ?
        GROUP BY l.provider""", (*who, generation, json.dumps(clients),
                                 max(last+1, checked-retrieval_feedback.RETENTION), checked)):
        counts[provider] = n
        counts["added"] += added or 0
        counts["timeout"] += late or 0
    return counts


def _choices(counts):
    out = ["observe"]
    if counts["reads"] < 3:
        return out
    if counts["prior_absent"]:
        out.append("scope")
    if counts["prior_returned"]:
        out.append("revision")
    if counts["alias"]:
        out.append("alias")
    if counts["flash"] and counts["added"] < counts["flash"]:
        out.append("rewrite")
    if counts["timeout"]:
        out.append("latency")
    if counts["new"] and counts["reads"] > counts["returned"]:
        out.append("coverage")
    return out


def message(counts):
    choices = _choices(counts)
    schema = dict(type="object", properties=dict(focus=dict(type="string", enum=choices)),
                  required=["focus"], additionalProperties=False)
    return dict(system=_SYS, text=json.dumps(dict(counts=counts, choices=choices)),
                brain_schema=schema, retrieval_review=True)


def _reserve(db, queue, today):
    for row in db.execute("""SELECT r.* FROM astra_daily_runs r JOIN automation_modes a
        ON r.project=a.project AND r.owner=a.owner AND a.generation=r.generation
        WHERE r.day=? AND NOT EXISTS(SELECT 1 FROM automation_lookup_reviews x WHERE
          x.project=r.project AND x.owner=r.owner AND x.day=r.day) ORDER BY r.checked""", (today,)):
        who = row["project"], row["owner"]
        batch = _batch(db, queue, who, row["checked"])
        if not batch:
            continue
        binding, counts, events = batch
        job = new_id()
        import model_roles,agent_tools
        try:
            model = model_roles.selected(db,who,queue,"astra")
        except agent_tools.Obsolete:
            continue
        payload = message(counts)
        # Small samples have no choice to make. Leave the observations available
        # for the next daily run within the anonymous retention window.
        if len(_choices(counts)) < 2:
            continue
        agent_policy.admit(db, who, job, "astra", model.model, payload,destination=model)
        db.execute("INSERT INTO automation_lookup_reviews VALUES(?,?,?,?,?,'running',?,'',?)",
                   (*who, today, job, binding, json.dumps(counts), row["checked"]))
        db.executemany("INSERT INTO automation_lookup_checked VALUES(?,?)", events)
        db.execute("""DELETE FROM automation_lookup_reviews WHERE project=? AND owner=? AND day NOT IN
            (SELECT day FROM automation_lookup_reviews WHERE project=? AND owner=? ORDER BY day DESC LIMIT 30)""",
            (*who, *who))
        return who, job, binding, model, payload, events


def tick(queue, *, now=None):
    """Cloud worker only, after the existing daily scan. No wall-clock scheduler or user prompt log."""
    now = int(time.time() if now is None else now)
    if queue.stop.is_set() or getattr(queue, "_lookup_check", 0) > now:
        return False
    queue._lookup_check = now + 90
    today = datetime.fromtimestamp(now, agent_policy.SHANGHAI).date().isoformat()
    try:
        with queue.store.db() as db:
            if not db.execute("SELECT 1 FROM automation_lookup_grants LIMIT 1").fetchone():
                return False
            if not db.execute("SELECT 1 FROM astra_daily_runs WHERE day=? LIMIT 1", (today,)).fetchone():
                return False
        with queue.store.db(True) as db:
            plan = _reserve(db, queue, today)
    except agent_ledger.BudgetExceeded:
        return False
    if not plan:
        return False
    who, job, binding, model, payload, events = plan
    start = time.monotonic()
    state, actual, usage, reason, choice = "error", None, {}, "model", ""
    try:
        reply = agent_models.role_complete("astra", model, payload)
        actual, usage = reply.actual, reply.usage
        item = reply.item
        if (actual in agent_models.versions(model.model) and type(item) is dict and set(item) == {"focus"}
                and item["focus"] in json.loads(payload["text"])["choices"]):
            state, reason, choice = "ok", None, item["focus"]
        else:
            state, reason = "invalid", "invalid"
    except agent_models.CallError as exc:
        actual, usage, reason = exc.actual, exc.usage, exc.code
    except Exception:
        pass
    elapsed = int((time.monotonic() - start) * 1000)
    with queue.store.db(True) as db:
        agent_policy.finish(db, who, job, "astra", state, usage, elapsed, actual, reason)
        scope = _scope(db, queue, who)
        if (queue.stop.is_set() or not scope or scope[1] != binding
                or not _current(db, who, events)):
            state, choice = "stale", ""
        db.execute("UPDATE automation_lookup_reviews SET state=?,focus=? WHERE job=?", (state, choice, job))
    queue._lookup_check = 0
    return True


def _current(db, who, events):
    ids = [event for event, _ in events]
    return len(events) == db.execute("""SELECT count(*) FROM learn_events e
        JOIN automation_lookup_checked v ON v.event=e.id
        JOIN notes n ON n.id=e.note AND n.project=e.project AND n.owner=e.owner AND n.revision=e.applied_revision
        WHERE e.project=? AND e.owner=? AND e.id IN (SELECT value FROM json_each(?))
        AND e.status IN ('added','updated','merged') AND n.status='active' AND n.scope='private'
        AND NOT EXISTS(SELECT 1 FROM agent_private p WHERE p.note=e.note)""",
        (*who, json.dumps(ids))).fetchone()[0]


def latest(db, who):
    r = db.execute("""SELECT r.day,r.state,r.focus,r.counts,l.status,l.total_tokens FROM automation_lookup_reviews r
        JOIN agent_ledger l ON l.job=r.job AND l.provider='astra' AND l.project=r.project AND l.owner=r.owner
        WHERE r.project=? AND r.owner=? ORDER BY r.day DESC LIMIT 1""", who).fetchone()
    if not r:
        return None
    state = r["status"] if r["state"] == "running" else r["state"]
    return dict(day=r["day"], state=state, focus=r["focus"], counts=json.loads(r["counts"]),
                tokens=r["total_tokens"])
