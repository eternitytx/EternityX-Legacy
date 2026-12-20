"""Daily, bounded trials. Astra selects on training scores, the server alone opens the holdout."""
from dataclasses import dataclass
from datetime import datetime
import json
import logging
import time

import agent_ledger
import automation_policy
from file_guard import local_scan
import lookup_review
from memory import digest, new_id, stamp
import retrieval_brain as brain
import retrieval_policy as policy

LOG = logging.getLogger(__name__)
METRICS = policy.METRICS


def recover(db):
    # There is no durable model request or plaintext sample to replay after a crash.
    db.execute("""UPDATE retrieval_experiments SET state='failed',reason='interrupted',updated=?
        WHERE state IN ('checking','deciding','validating')""", (stamp(),))


def monitor(queue):
    """Cheap local health checks also run between scheduled trials. Do not block interactive reads."""
    now = time.monotonic()
    if queue.stop.is_set() or getattr(queue, "_optimization_guard", 0) > now:
        return
    queue._optimization_guard = now + 30
    with queue.store.db() as db:
        db.execute("BEGIN")
        pending = []
        for row in db.execute("SELECT * FROM retrieval_experiments WHERE state='active'"):
            who = row["project"], row["owner"]
            lease = policy.lease(db, queue, who)
            if lease and policy.guard(db, queue, who, row, lease):
                pending.append((who, row["id"]))
    for who, uid in pending:
        with queue.store.db(True) as db:
            current = policy.selected(db, who)
            lease = policy.lease(db, queue, who)
            if current and current["id"] == uid and lease:
                reason = policy.guard(db, queue, who, current, lease)
                if reason:
                    policy.rollback(db, queue, who, uid, reason)


@dataclass(frozen=True)
class Run:
    who: tuple
    job: str
    day: str
    lease: tuple
    parent: str
    base: dict
    watermark: int

    def current(self, db, queue, refs=()):
        import retrieval_replay as replay
        row = policy.selected(db, self.who)
        if (queue.stop.is_set() or (row["id"] if row else "") != self.parent
                or not db.execute("""SELECT 1 FROM retrieval_experiments WHERE id=?
                    AND state IN ('checking','deciding','validating')""", (self.job,)).fetchone()
                or policy.lease(db, queue, self.who) != self.lease
                or _watermark(db, self.who) != self.watermark):
            return False
        if row and not policy.valid(db, queue, self.who, row, self.lease):
            return False
        return not refs or replay.live(db, queue.store, self.who, refs)

    def set(self, db, state, reason="", **columns):
        # Column names are internal constants. A revocation wins over any later step.
        fields = dict(state=state, reason=reason, updated=stamp(), **columns)
        db.execute("UPDATE retrieval_experiments SET " + ",".join(k+"=?" for k in fields)
                   + " WHERE id=? AND state IN ('checking','deciding','validating')",
                   (*fields.values(), self.job))


def _watermark(db, who):
    return db.execute("SELECT coalesce(max(seq),0) FROM memory_events WHERE project=? AND owner=?", who).fetchone()[0]


def _claim(db, queue, today):
    for row in db.execute("""SELECT d.project,d.owner FROM astra_daily_runs d JOIN retrieval_consents g
        ON d.project=g.project AND d.owner=g.owner JOIN automation_modes a
        ON d.project=a.project AND d.owner=a.owner AND d.generation=a.generation
        WHERE d.day=? AND NOT EXISTS (SELECT 1 FROM retrieval_experiments x WHERE
          x.project=d.project AND x.owner=d.owner AND x.day=d.day) ORDER BY d.checked""", (today,)):
        who = tuple(row)
        binding = policy.lease(db, queue, who)
        if not binding:
            continue
        current = policy.selected(db, who)
        if current and (reason := policy.guard(db, queue, who, current, binding)):
            policy.rollback(db, queue, who, current["id"], reason)
            current = policy.selected(db, who)
        base = policy._decode(current["candidate"]) if current else policy.DEFAULT
        trial = Run(who, new_id(), today, binding, current["id"] if current else "", base, _watermark(db, who))
        db.execute("""INSERT INTO retrieval_experiments
            (id,project,owner,day,state,consent,scope,parent,baseline,candidate,updated)
            VALUES(?,?,?,?,'checking',?,?,?,?,?,?)""",
            (trial.job, *who, today, *binding[:2], trial.parent, json.dumps(base), json.dumps(base), stamp()))
        return trial


def _feedback(db, queue, trial):
    scope = lookup_review._scope(db, queue, trial.who)
    if not scope:
        return {}
    # Read-only use can reveal delays even on days with no confirmed writes.
    # Do not re-send the same traffic across overlapping 72-hour windows.
    last, checked = db.execute("""SELECT max(CASE WHEN e.day<? THEN d.checked ELSE 0 END),
        max(CASE WHEN e.day=? THEN d.checked ELSE 0 END)
        FROM retrieval_experiments e JOIN astra_daily_runs d USING(project,owner,day)
        WHERE e.project=? AND e.owner=? AND e.consent=?""",
        (trial.day, trial.day, *trial.who, trial.lease[0])).fetchone()
    last = max(last, int(policy._consent(db, trial.who)["issued"]))
    if last >= checked:
        return {}
    r = db.execute("""SELECT * FROM automation_lookup_reviews WHERE project=? AND owner=? AND day=?
                      AND state='ok' AND binding=?""", (*trial.who, trial.day, scope[1])).fetchone()
    routes = lookup_review.route_counts(db, trial.who, scope[0], automation_policy.generation(db, trial.who),
                                        last, checked)
    if r:
        return dict(json.loads(r["counts"]), focus=r["focus"], **routes)
    return routes if routes["flash"] + routes["astra"] >= 3 else {}


def _variants(db, trial):
    options = policy.variants(trial.base)
    # A user rollback cannot be undone by tomorrow's unattended job. A new opt-in resets this veto.
    for key, in db.execute("""SELECT choice FROM retrieval_experiments WHERE project=? AND owner=?
            AND consent=? AND state='rolled_back' AND reason IN ('manual','latency','regression','unsafe')""",
            (*trial.who, trial.lease[0])):
        options.pop(key, None)
    return options


def _refs(samples):
    return [tuple(s.ref) for s in samples]


def _keys(sample):
    # These are group/record identities, never a hash of the user's query.
    return sample.group, digest("note:" + sample.ref[0])


def _prepare(db, queue, run):
    """Do not score the blind fold until the model decision is committed."""
    import retrieval_replay as replay
    if not run.current(db, queue):
        return dict(state="stale", reason="scope")
    store, who = queue.store, run.who
    if run.parent:
        active = policy.selected(db, who)
        refs = json.loads(active["refs"])
        prior = policy._decode(active["baseline"])
        # Re-measure yesterday's winner against its exact parent with the current index.
        # That fold never goes to the planner, even when its scores are worse.
        _, check = replay.build(db, store, who, prefer=[r[0] for r in refs])
        if len(check) >= policy.MIN_GROUPS:
            watch = replay.evaluate(db, store, who, check, prior, {"current": run.base})["current"]
            if policy.regresses(watch, len(check)):
                return dict(state="revert", reason="unsafe" if watch["unsafe"] else "regression", report=watch)
    seen = {r[0] for r in db.execute("SELECT key FROM retrieval_groups WHERE project=? AND owner=?", who)}
    tried = {tuple(r) for raw, in db.execute("""SELECT train_refs FROM retrieval_experiments
        WHERE project=? AND owner=? AND consent=? AND state IN
        ('active','previous','rolled_back','rejected','kept')""", (*who, run.lease[0])) for r in json.loads(raw)}
    train, blind = replay.build(db, store, who, exclude=seen, seen=tried)
    train = [s for s in train if seen.isdisjoint(_keys(s))]
    prior_ids = {uid for uid, _ in tried}
    blind = [s for s in blind if seen.isdisjoint(_keys(s)) and s.ref[0] not in prior_ids]
    if run.parent and len(train) >= policy.MIN_GROUPS and set(_refs(train)).isdisjoint(tried):
        # Compare new topics with the predecessor too, before fitting the next adjustment.
        fresh = replay.evaluate(db, store, who, train, prior, {"current": run.base})["current"]
        if policy.regresses(fresh, len(train)):
            return dict(state="revert", reason="unsafe" if fresh["unsafe"] else "regression", report=fresh)
    if min(len(train), len(blind)) < policy.MIN_GROUPS:
        return dict(state="insufficient", reason="insufficient", train=train, blind=blind)
    train_keys = {k for s in train for k in _keys(s)}
    blind_keys = {k for s in blind for k in _keys(s)}
    if (len(train_keys) != 2 * len(train) or len(blind_keys) != 2 * len(blind)
            or not train_keys.isdisjoint(blind_keys)):
        return dict(state="rejected", reason="unsafe")
    options = _variants(db, run)
    feedback = _feedback(db, queue, run)
    if not feedback and set(_refs(train)) <= tried:
        return dict(state="unchanged", reason="unchanged", train=train, blind=blind)
    signature = digest(json.dumps([run.lease[:2], run.parent, options, _refs(train), feedback,
                                   run.day if feedback else ""], sort_keys=True))
    if db.execute("""SELECT 1 FROM retrieval_experiments WHERE project=? AND owner=? AND signature=?
                    AND state IN ('kept','rejected')""", (*who, signature)).fetchone():
        return dict(state="unchanged", reason="unchanged", train=train, blind=blind)
    results = replay.evaluate(db, store, who, train, run.base, options) if options else {}
    training = {k: {m: r[m] for m in METRICS} for k, r in results.items()
                if k in options and policy.improves(r, len(train))}
    data = dict(train=train, blind=blind, training=training, feedback=feedback, signature=signature,
                variants=options)
    if not training:
        return dict(data, state="kept", reason="no_gain")
    return dict(data, state="deciding")


def _dispatch(db, queue, run, batch):
    train, blind = batch.get("train", ()), batch.get("blind", ())
    if not run.current(db, queue, _refs(train)):
        run.set(db, "stale", "scope")
        return
    fields = dict(train=len(train), train_refs=json.dumps(_refs(train)), holdout=len(blind),
                  signature=batch.get("signature", ""),
                  training=json.dumps(batch.get("training", {})))
    state, reason = batch["state"], batch.get("reason", "")
    if state == "revert":
        policy.rollback(db, queue, run.who, run.parent, reason)
        fields["holdout"] = batch["report"]["n"]
        run.set(db, "rejected", reason, report=json.dumps(batch["report"]), **fields)
        return
    if state != "deciding":
        run.set(db, state, reason, **fields)
        return
    req = brain.reserve(db, queue, run.who, run.job, run.base, batch["training"], batch["feedback"])
    run.set(db, "deciding", **fields)
    return req


def _decision(db, queue, run, req, answer, batch):
    train, blind = batch["train"], batch["blind"]
    # Settle even if a new reader configuration prevents checking a source.
    try:
        permitted = run.current(db, queue, _refs(train))
    except Exception:
        permitted = False
    state, choice = brain.finish(db, req, answer, current=permitted)
    if state != "ok":
        run.set(db, "stale" if state == "stale" else "failed", state if state != "error" else answer.reason or state)
        return
    if choice == "keep":
        run.set(db, "kept", "keep", choice=choice)
        return
    # Consume a blind group once, even if evaluation later fails or the service stops.
    db.executemany("INSERT INTO retrieval_groups VALUES(?,?,?,?)",
                   [(*run.who, key, run.job) for s in blind for key in _keys(s)])
    config = batch["variants"][choice]
    run.set(db, "validating", choice=choice, candidate=json.dumps(config))
    return choice


def _validate(queue, run, batch, choice):
    import retrieval_replay as replay
    store, who, blind = queue.store, run.who, batch["blind"]
    refs = _refs(batch["train"]) + _refs(blind)
    with store.db() as db, local_scan():
        db.execute("BEGIN")
        report = None
        if run.current(db, queue, refs):
            result = replay.evaluate(db, store, who, blind, run.base, {choice: batch["variants"][choice]})
            report = result[choice]
    with store.db(True) as db:
        if not report or not run.current(db, queue, refs):
            run.set(db, "stale", "scope")
            return
        if not policy.improves(report, len(blind), independent=True):
            reason = ("unsafe" if report.get("unsafe") else "regression"
                      if report.get("regressions") else "no_gain")
            run.set(db, "rejected", reason, report=json.dumps(report))
            return
        if run.parent:
            # Preserve the provenance of inherited settings as long as they can still be used.
            parent = policy.selected(db, who)
            refs = list(dict.fromkeys([*refs, *map(tuple, json.loads(parent["refs"]))]))
            db.execute("UPDATE retrieval_experiments SET state='previous' WHERE id=?", (run.parent,))
        run.set(db, "active", refs=json.dumps(refs), report=json.dumps(report))
        db.execute("INSERT INTO retrieval_changes VALUES(?,?,?,?,?,?)",
                   (*who, run.job, "activate", run.parent, stamp()))


def tick(queue, *, now=None):
    """Same Shanghai date and single model worker as daily review. Never spawn a scheduler."""
    now = int(time.time() if now is None else now)
    if queue.stop.is_set() or getattr(queue, "_optimization_check", 0) > now:
        return False
    queue._optimization_check = now + 60
    today = datetime.fromtimestamp(now, agent_ledger.SHANGHAI).date().isoformat()
    store = queue.store
    with store.db() as db:
        if not db.execute("""SELECT 1 FROM retrieval_consents g JOIN astra_daily_runs d
                ON g.project=d.project AND g.owner=d.owner AND d.day=? WHERE NOT EXISTS(
                SELECT 1 FROM retrieval_experiments x WHERE x.project=g.project AND x.owner=g.owner
                AND x.day=d.day) LIMIT 1""", (today,)).fetchone():
            return False
    with store.db(True) as db:
        run = _claim(db, queue, today)
    if not run:
        return False
    try:
        with store.db() as db, local_scan():
            db.execute("BEGIN")
            batch = _prepare(db, queue, run)
        with store.db(True) as db:
            req = _dispatch(db, queue, run, batch)
        if req:
            reply = brain.decide(req)
            with store.db(True) as db:
                choice = _decision(db, queue, run, req, reply, batch)
            if choice:
                _validate(queue, run, batch, choice)
    except Exception as exc:
        reason = "budget" if isinstance(exc, agent_ledger.BudgetExceeded) else "error"
        LOG.warning("Retrieval trial deferred (%s)", type(exc).__name__)
        with store.db(True) as db:
            run.set(db, "failed", reason)
    queue._optimization_check = 0
    return True
