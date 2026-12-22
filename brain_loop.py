"""Owner-scoped orchestration on the existing model worker.

The journal has only version references, integers, closed decisions and hashes.
Rebuild the request from live evidence before dispatch, settlement and display.
"""
import json
import logging
import time

import agent_cycle
import agent_ledger
import agent_models as models
import agent_policy as limits
import automation_policy as policy
import brain_filing
import brain_protocol
import brain_search
import brain_sources
import brain_store
import curator_search
import curator_store
from file_guard import local_scan
import managed_evidence
import history_index
from memory import digest, new_id

LOG = logging.getLogger(__name__)
PROVIDERS = {"plan": "astra", "extract": "flash", "decide": "astra"}


def enabled(db, who):
    return policy.allows(db, who, "global_cloud", provider="astra")


def _ref(c):
    return dict(id=c["id"], revision=c["revision"])


def _rows(cards):
    return [dict(source=i, title=c["title"], body=c["body"], topics=brain_filing.topics(c))
            for i, c in enumerate(cards, 1)]


def _json(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _signature(db, who, cards):
    # Also bind topic numbering, event identity and the approved provider versions.
    route = [(i, c["history"], c.get("history_groups")) for i, c in enumerate(cards) if c.get("history")]
    purpose = ["document-v1", route] if route else "brain-v1"
    return digest(_json([purpose, policy.record(db, who)["providers"],
                         [[c["event"]["id"], _ref(c)] for c in cards], _rows(cards)]))


def _pool(db, who, queue, cards):
    result = {}
    for card in cards.values():
        if card["metadata"] or not brain_sources.load(db, who, queue, [_ref(card)], "astra"):
            continue
        try:
            brain_protocol.message("plan", _rows([card]))
        except ValueError:
            continue
        result[card["id"]] = card
    return result


def _fit(db, who, queue, pool, ids, extras, size, *, flash=False):
    ids = list(ids)
    for uid in extras:
        if len(ids) >= size:
            break
        if uid in ids or uid not in pool:
            continue
        refs = [_ref(pool[k]) for k in ids + [uid]]
        if not brain_sources.load(db, who, queue, refs, "astra"):
            continue
        if flash and not brain_sources.load(db, who, queue, refs, "flash"):
            continue
        ids.append(uid)
    return [pool[k] for k in ids]


def seed(queue, who, generation, epoch, cards):
    """Only after publication. Existing base revisions do not trigger another paid plan."""
    with queue.store.db() as db, local_scan():
        db.execute("BEGIN")
        if not enabled(db, who) or policy.generation(db, who) != generation:
            return
        seen = set()
        for row in db.execute("""SELECT refs,base_count FROM brain_runs
                WHERE project=? AND owner=? AND generation=?""", (*who, generation)):
            seen.update((r["id"], r["revision"]) for r in json.loads(row["refs"])[:row["base_count"]])
        pending = {uid: c for uid, c in cards.items() if (uid, c["revision"]) not in seen}
        pool = _pool(db, who, queue, pending)
        if not pool:
            return
        index = curator_search.build(db, queue.store, who, pool)
        batches = []
        available = list(pool)
        while available and not queue.stop.is_set():
            ids = brain_search.seed(index, pool, available)
            batch = _fit(db, who, queue, pool, [], ids or available[:1], 3)
            consumed = {c["id"] for c in batch} or {available[0]}
            available = [key for key in available if key not in consumed]
            if batch:
                batches.append((_signature(db, who, batch), _json(list(map(_ref, batch))), len(batch)))
    if not batches:
        return
    now = int(time.time())
    with queue.store.db(True) as db:
        if (not enabled(db, who) or policy.generation(db, who) != generation
                or curator_store.epoch(db, who) != epoch):
            return
        db.executemany("""INSERT INTO brain_runs(
            job,project,owner,generation,signature,refs,base_count,step,state,
            plan,findings,verdict,reason,created,updated,due)
            VALUES(?,?,?,?,?,?,?,'plan','queued','{}','{}','{}','',?,?,?)
            ON CONFLICT(project,owner,generation,signature) DO NOTHING""",
            [(new_id()[:24], *who, generation, sig, refs, count, now, now, now) for sig, refs, count in batches])
    queue.wake[True].set()


def _live(db, who, queue, job):
    if job["generation"] != policy.generation(db, who) or not enabled(db, who):
        return []
    refs = json.loads(job["refs"])
    cards = brain_sources.load(db, who, queue, refs, "astra")
    if (not cards or _signature(db, who, cards) != job["signature"]
            or any(not c.get("history") and not db.execute(
                "SELECT 1 FROM curator_plans WHERE project=? AND owner=? AND generation=? AND note=? AND revision=?",
                (*who, job["generation"], c["id"], c["revision"])).fetchone() for c in cards)):
        return []
    if job["step"] == "extract" or json.loads(job["plan"]).get("action") in ("delegate", "expand"):
        if not brain_sources.load(db, who, queue, refs, "flash"):
            return []
    return cards


def _expand(queue, who, job, plan):
    # Reuse the current private vector projection. Recheck the entire extended
    # batch jointly; embedding retrieval never grants either model access.
    with queue.store.db() as db, local_scan():
        db.execute("BEGIN")
        base = _live(db, who, queue, job)
        if not base:
            return []
        pool = {c["id"]: c for c in base}
        for row in db.execute("""SELECT note,revision FROM curator_plans
                WHERE project=? AND owner=? AND generation=?
                AND json_extract(plan,'$.metadata')=0 ORDER BY note""", (*who, job["generation"])):
            if row["note"] in pool:
                continue
            ref = dict(id=row["note"], revision=row["revision"])
            more = brain_sources.load(db, who, queue, [ref], "astra")
            if more:
                pool[row["note"]] = more[0]
        index = curator_search.build(db, queue.store, who, pool)
        ids = [c["id"] for c in base]
        extras = brain_search.expand(index, pool, ids, plan["focus"], plan["goal"])
        return _fit(db, who, queue, pool, ids, extras, 5, flash=True)


def _mark(db, job, state, reason, delay=0):
    now = int(time.time())
    db.execute("UPDATE brain_runs SET state=?,reason=?,updated=?,due=? WHERE job=?",
               (state, reason, now, now + delay, job["job"]))


def _independent(job):
    # The final Astra step was already planned. A valid Flash response,
    # even with no findings, always has a "findings" key.
    return (job["step"] == "decide" and not json.loads(job["findings"])
            and json.loads(job["plan"]).get("action") in ("delegate", "expand"))


def _continue_decision(db):
    """Only a verified but unusable Flash answer permits the unsent final step.

    Both API failures and ambiguous charges remain terminal. Never retry
    extraction, change providers, or move any new source across boundaries.
    """
    db.execute("""UPDATE brain_runs AS b SET state='queued',step='decide',
            reason='independent',due=0,updated=?
        WHERE b.state='failed' AND b.step='extract' AND b.reason='evidence'
          AND b.findings='{}' AND json_extract(b.plan,'$.action') IN ('delegate','expand')
          AND EXISTS (SELECT 1 FROM agent_ledger l JOIN agent_dispatch d
            ON d.job=l.job AND l.provider=d.provider
            WHERE l.project=b.project AND l.owner=b.owner AND l.job=b.job||'-extract'
              AND l.provider='flash' AND l.status='invalid'
              AND d.diagnostic='evidence' AND d.returned_model IN (SELECT value FROM json_each(?)))
          AND EXISTS (SELECT 1 FROM agent_ledger a
            WHERE a.project=b.project AND a.owner=b.owner AND a.provider='astra'
              AND a.job=b.job||'-plan' AND a.status='ok')
          AND NOT EXISTS (SELECT 1 FROM agent_ledger WHERE job=b.job||'-decide')
          AND NOT EXISTS (SELECT 1 FROM agent_dispatch WHERE job=b.job||'-decide')""",
        (int(time.time()), _json(models.VERSIONS["flash"])))


def recover(db):
    _continue_decision(db)
    db.execute("""UPDATE brain_runs SET state='failed',reason='interrupted',updated=?
        WHERE state='running'""", (int(time.time()),))


def _job_id(job):
    return job["job"] + "-" + job["step"]


def _message(job, cards):
    plan = json.loads(job["plan"]) or None
    findings = json.loads(job["findings"]) or None
    return history_index.annotate(brain_protocol.message(job["step"], _rows(cards), plan, findings), cards)


def _reserve(queue):
    sql = f"""SELECT * FROM brain_runs WHERE state='queued' AND due<=? {policy.hold.READY}
        ORDER BY step='plan',created,rowid LIMIT 1"""
    now = int(time.time())
    with queue.store.db() as db:
        if not db.execute(sql, (now,)).fetchone():
            return
    with queue.store.db(True) as db, local_scan():
        job = db.execute(sql, (now,)).fetchone()
        if not job or queue.stop.is_set():
            return
        who = (job["project"], job["owner"])
        provider = PROVIDERS[job["step"]]
        cards = _live(db, who, queue, job)
        if not cards:
            _mark(db, job, "stale", "authorization")
            return False
        model = queue.providers_for(who)[provider]
        try:
            if _independent(job):
                cards = cards[:job["base_count"]]
            msg = _message(job, cards)
            if _independent(job):
                msg["system"] += "本批提炼结果未通过校验，已丢弃。仅凭规划时的原始依据独立判断，依据不足选 hold。"
            if job["step"] == "plan" and not policy.cloud_allowed(
                    db, who, queue, "flash", [c["event"] for c in cards]):
                msg["system"] += "本批不能委派。action 只允许 decide 或 stop。"
                msg["brain_schema"]["properties"]["action"]["enum"] = ["decide", "stop"]
            limits.admit(db, who, _job_id(job), provider, model.model, msg)
        except agent_ledger.BudgetExceeded:
            charged = db.execute("SELECT 1 FROM agent_ledger WHERE job=?", (_job_id(job),)).fetchone()
            if charged:
                _mark(db, job, "failed", "interrupted")
            else:
                _mark(db, job, "queued", "budget", 300)
            return False
        except ValueError:
            _mark(db, job, "failed", "input")
            return False
        _mark(db, job, "running", "")
        return dict(job), who, cards, provider, model, msg


def _advance(db, who, queue, job, item, expanded):
    live = _live(db, who, queue, job)
    if not live:
        _mark(db, job, "stale", "authorization")
        return
    step, state, reason = job["step"], "queued", ""
    if step == "plan":
        action = item["action"]
        if action == "stop":
            state, reason = "done", "stop"
        elif action == "decide":
            step = "decide"
        else:
            step = "extract"
            if action == "expand":
                refs = list(map(_ref, expanded))
                live = brain_sources.load(db, who, queue, refs, "astra") if refs else []
            if not live or not brain_sources.load(db, who, queue, list(map(_ref, live)), "flash"):
                _mark(db, job, "stale", "authorization")
                return
        db.execute("UPDATE brain_runs SET plan=?,refs=?,signature=? WHERE job=?",
                   (_json(item), _json(list(map(_ref, live))), _signature(db, who, live), job["job"]))
    elif step == "extract":
        db.execute("UPDATE brain_runs SET findings=? WHERE job=?", (_json(item), job["job"]))
        step = "decide"
    else:
        db.execute("UPDATE brain_runs SET verdict=? WHERE job=?", (_json(item), job["job"]))
        state, reason = "done", "independent" if _independent(job) else "decided"
    db.execute("UPDATE brain_runs SET step=? WHERE job=?", (step, job["job"]))
    _mark(db, job, state, reason)


def batch(queue):
    """One network operation between higher-priority jobs, never in a transaction."""
    work = _reserve(queue)
    if not work:
        return work is False
    job, who, cards, provider, model, msg = work
    status, reason, usage, actual = "error", "model", {}, None
    start = time.monotonic()
    expanded = None
    try:
        reply = models.complete(provider, model, msg)
        usage = reply.usage
        if reply.actual not in models.VERSIONS[provider]:
            raise models.CallError("mismatch", usage=usage)
        actual = reply.actual
        if job["step"] == "plan":
            def route(plan):
                return plan, _expand(queue, who, job, plan) if plan["action"] == "expand" else None
            item, expanded = agent_cycle.step(msg, reply.item,
                lambda value: brain_protocol.validate("plan", value, _rows(cards)),
                dict.fromkeys(("expand", "delegate", "decide", "stop"), route), key="action")
        else:
            item = brain_protocol.validate(job["step"], reply.item, _rows(cards))
        status, reason = "ok", ""
    except models.CallError as exc:
        usage = exc.usage
        actual = exc.actual if exc.actual in models.VERSIONS[provider] else None
        if exc.code in ("auth", "unavailable", "rate", "timeout", "invalid", "mismatch"):
            reason = exc.code
        if reason in ("invalid", "mismatch"):
            status = "invalid"
    except ValueError:
        status, reason = "invalid", "evidence"
    except Exception as exc:
        LOG.warning("Brain step failed (%s)", type(exc).__name__)
    elapsed = round((time.monotonic() - start) * 1000)
    with queue.store.db(True) as db:
        live = db.execute("SELECT 1 FROM brain_runs WHERE job=? AND state='running'", (job["job"],)).fetchone()
        if (reason == "unavailable" and not usage and actual is None
                and managed_evidence.release_unsent(db, who, _job_id(job), provider)):
            if live:
                _mark(db, job, "queued", "unavailable", 300)
            return True
        limits.finish(db, who, _job_id(job), provider, status, usage, elapsed, actual, reason or None)
        if not live:
            return True
        if status != "ok":
            _mark(db, job, "failed", reason)
            if reason == "evidence" and provider == "flash" and actual:
                _continue_decision(db)
            if status == "error" or reason == "mismatch":
                db.execute("""UPDATE brain_runs SET due=? WHERE project=? AND owner=? AND state='queued'
                    AND (step='extract')=?""", (int(time.time()) + 300, *who, provider == "flash"))
            return True
    with queue.store.db(True) as db, local_scan():
        if db.execute("SELECT 1 FROM brain_runs WHERE job=? AND state='running'", (job["job"],)).fetchone():
            try:
                _advance(db, who, queue, job, item, expanded)
            except (KeyError, TypeError, ValueError):
                _mark(db, job, "failed", "evidence")
    return True


def project(db, who, cards, plans, queue=None, *, batches=None):
    """Overlay verified decisions in memory. Never turn them into fresh evidence."""
    if not enabled(db, who) or not cards:
        return
    results = db.execute("""SELECT * FROM brain_runs WHERE project=? AND owner=? AND generation=?
        AND state='done' AND step='decide' ORDER BY updated DESC,rowid DESC""",
        (*who, policy.generation(db, who)))
    # Release the read cursor before rebuilding each batch's source material.
    for result in results.fetchall():
        refs = json.loads(result["refs"])
        if any(r["id"] not in cards or _ref(cards[r["id"]]) != r for r in refs):
            continue
        live = _live(db, who, queue, result)
        if not live:
            continue
        try:
            decision = brain_protocol.validate("decide", json.loads(result["verdict"]), _rows(live))
        except ValueError:
            continue
        # Additional peers supply evidence only. Each revision has one
        # primary batch whose decision may change its own displayed route.
        decision["decisions"] = [d for d in decision["decisions"] if d["source"] <= result["base_count"]]
        if batches is not None:
            review = {d["source"] for d in decision["decisions"] if d["action"] == "review"}
            for i, c in enumerate(live[:result["base_count"]], 1):
                if i not in review:
                    batches.setdefault(c["id"], result["job"])
        brain_filing.apply(cards, plans, [c["id"] for c in live], decision)
