"""Evidence-driven cross-batch work on the existing local and cloud workers."""
from collections import defaultdict
import json
import logging
import time
import unicodedata

import agent_ledger
import agent_models
import agent_policy
import automation_policy as policy
import brain_loop
import brain_sources
import curator_search
import curator_store
from file_guard import local_scan
import horizon_graph
import history_index
import horizon_protocol
import horizon_store
import horizon_taxonomy
import horizon_terms
import managed_evidence
from memory import digest, new_id

LOG = logging.getLogger(__name__)
_json = brain_loop._json
_ref = brain_loop._ref


def _base(db, who, queue, gen, wanted=None):
    """Previous jobs identify batches; only original authorized revisions can be evidence."""
    cards, batches, goals, order = {}, {}, {}, {}
    sql = """SELECT rowid AS serial,* FROM brain_runs WHERE project=? AND owner=? AND generation=?
        AND state='done' AND step='decide' ORDER BY rowid"""
    for job in db.execute(sql, (*who, gen)):
        if wanted is not None and not any(r["id"] in wanted for r in json.loads(job["refs"])[:job["base_count"]]):
            continue
        live = brain_loop._live(db, who, queue, job)
        if not live:
            continue
        review = {d["source"] for d in json.loads(job["verdict"]).get("decisions", [])
                  if d["action"] == "review"}
        for i, card in enumerate(live[:job["base_count"]], 1):
            uid = card["id"]
            if i in review or wanted is not None and uid not in wanted:
                continue
            cards[uid], batches[uid] = card, job["job"]
            goals[uid] = json.loads(job["plan"])["goal"]
            order[uid] = job["serial"]
    return cards, batches, goals, order


def _key(label):
    return " ".join(unicodedata.normalize("NFKC", label).casefold().split())


def _anonymous(cards, batches):
    labels, words, numbers, rows = [], {}, {}, []
    common = horizon_terms.shared(cards)
    for i, card in enumerate(cards, 1):
        terms = []
        text = _key(card["title"] + " " + card["body"])
        choices = [t for t in common if _key(t) in text] + horizon_terms.terms(card)
        for name in choices:
            key = _key(name)
            if not key or not name.isprintable() or len(name) > 60:
                continue
            if key not in words and len(labels) < 32:
                labels.append(name)
                words[key] = len(labels)
            if key in words and words[key] not in terms:
                terms.append(words[key])
        batch = numbers.setdefault(batches[card["id"]], len(numbers)+1)
        rows.append(dict(source=i, title=card["title"], body=card["body"], batch=batch, terms=terms))
    return rows, labels


def _bundle(db, who, queue, refs, batches, goal, continuation):
    if len({batches.get(r["id"]) for r in refs}) < 2:
        return
    cards = brain_sources.load(db, who, queue, refs, "astra")
    if not cards:
        return
    rows, labels = _anonymous(cards, batches)
    try:
        message = horizon_protocol.message(rows, labels, goal, continuation=continuation)
        history_index.annotate(message, cards)
    except ValueError:
        return
    # Bind ordinal references and the exact term vocabulary. Store only this
    # digest, never the source text, generated names, or a raw model response.
    route = [(i, c["history"], c.get("history_groups")) for i, c in enumerate(cards) if c.get("history")]
    purpose = ["history-horizon-v1", route] if route else "horizon-v1"
    signature = digest(_json([purpose, policy.record(db, who)["providers"], refs,
                              [batches[r["id"]] for r in refs], rows, labels, goal, continuation]))
    return signature, message, rows, labels


def _resolve(db, who, queue, job, batches=None):
    gen = job["generation"]
    if not brain_loop.enabled(db, who) or gen != policy.generation(db, who):
        return
    refs = json.loads(job["refs"])
    if batches is None:
        batches = _base(db, who, queue, gen, {r["id"] for r in refs})[1]
    if any(r["id"] not in batches for r in refs):
        return
    data = _bundle(db, who, queue, refs, batches, job["goal"], bool(job["parent"]))
    if data and data[0] == job["signature"]:
        return data


def _marker(db, who, gen):
    if not brain_loop.enabled(db, who) or policy.generation(db, who) != gen:
        return
    epoch = curator_store.epoch(db, who)
    if not db.execute("""SELECT 1 FROM curator_runs WHERE project=? AND owner=?
            AND generation=? AND epoch=?""", (*who, gen, epoch)).fetchone():
        return
    completed = tuple(db.execute("""SELECT count(*),max(rowid),max(updated) FROM brain_runs
            WHERE project=? AND owner=? AND generation=? AND state='done' AND step='decide'""",
            (*who, gen)).fetchone())
    # Never start an expensive graph pass while the initial batch is still streaming.
    if db.execute("""SELECT 1 FROM brain_runs WHERE project=? AND owner=? AND generation=?
            AND (state='running' OR (state='queued' AND due<=?)) LIMIT 1""",
            (*who, gen, int(time.time()))).fetchone():
        return
    results = tuple(db.execute("""SELECT count(*),max(rowid),max(updated) FROM horizon_jobs
            WHERE project=? AND owner=? AND generation=? AND state IN ('done','watch')""",
            (*who, gen)).fetchone())
    return digest(_json([gen, epoch, completed, results]))


def _plan(db, queue, who, gen):
    cards, batches, goals, order = _base(db, who, queue, gen)
    index = curator_search.build(db, queue.store, who, cards)
    groups = horizon_graph.components(index, cards, batches)
    jobs = list(db.execute("""SELECT * FROM horizon_jobs WHERE project=? AND owner=?
        AND generation=? ORDER BY depth DESC,rowid""", (*who, gen)))
    seen, covered, parents = set(), set(), set()
    edges, children, work = defaultdict(set), set(), []
    for job in jobs:
        refs = json.loads(job["refs"])
        seen.add(frozenset((r["id"], r["revision"]) for r in refs))
        if not all(r["id"] in cards and _ref(cards[r["id"]]) == r for r in refs):
            continue
        ids = {r["id"] for r in refs}
        covered.update(ids)
        for uid in ids:
            edges[uid].update(ids)
        if job["parent"]:
            children.add(job["parent"])

    def propose(anchor, goal, parent=None):
        if anchor not in cards or anchor not in index.cards:
            return
        # When resuming a watch, filter older inputs before nearest-neighbour
        # truncation. A large previous batch must not starve a new signal.
        pool = batches
        if parent and json.loads(parent["decision"])["next"] == "watch":
            pool = {k: v for k, v in batches.items() if k == anchor or order[k] > parent["watermark"]}
        options = horizon_graph.neighbors(index, cards, pool, anchor, goal)
        refs = [_ref(cards[anchor])]
        best = None
        for uid in options:
            if (uid not in cards or uid == anchor or uid in edges[anchor]
                    or batches[uid] == batches[anchor] or uid in {r["id"] for r in refs}):
                continue
            proposed = refs + [_ref(cards[uid])]
            data = _bundle(db, who, queue, proposed, batches, goal, bool(parent))
            if not data:
                continue
            refs, best = proposed, data
            if len(refs) == 4:
                break
        identity = frozenset((r["id"], r["revision"]) for r in refs)
        if not best or identity in seen:
            return
        seen.add(identity)
        ids = {r["id"] for r in refs}
        for key in ids:
            edges[key].update(ids)
        covered.update(ids)
        if parent:
            parents.add(parent["job"])
        work.append((best[0], _json(refs), goal, parent["job"] if parent else "",
                     parent["depth"] + 1 if parent else 0))

    for job in jobs:
        if job["state"] != "watch" or job["job"] in children:
            continue
        if not _resolve(db, who, queue, job, batches):
            continue
        decision = json.loads(job["decision"])
        uid = json.loads(job["refs"])[decision["focus"]-1]["id"]
        propose(uid, decision["goal"], job)
    for group in groups:
        for anchor in sorted(group, key=lambda k: (-order[k], k)):
            if anchor not in covered:
                propose(anchor, goals[anchor])
    return work, parents, (len(cards), len(set(batches.values())), len(groups))


def scan(queue):
    """A changed frontier gets one read snapshot and one short publication."""
    if queue.stop.is_set():
        return False
    with queue.store.db() as db, local_scan():
        db.execute("BEGIN")
        for who in policy.targets(db):
            gen = policy.generation(db, who)
            marker = _marker(db, who, gen)
            if marker and not db.execute("""SELECT 1 FROM horizon_scans WHERE project=? AND owner=?
                    AND generation=? AND signature=?""", (*who, gen, marker)).fetchone():
                break
        else:
            return False
        work, parents, counts = _plan(db, queue, who, gen)
    now = int(time.time())
    with queue.store.db(True) as db:
        if queue.stop.is_set() or marker != _marker(db, who, gen):
            return False
        for signature, refs, goal, parent, depth in work:
            sent = db.execute("""INSERT INTO horizon_jobs(job,project,owner,generation,signature,refs,
                    goal,parent,depth,state,decision,reason,created,updated,due)
                VALUES(?,?,?,?,?,?,?,?,?,'queued','{}','',?,?,?)
                ON CONFLICT(project,owner,generation,signature) DO NOTHING""",
                (new_id(), *who, gen, signature, refs, goal, parent, depth, now, now, now))
            if sent.rowcount and parent in parents:
                db.execute("""UPDATE horizon_jobs SET state='done',reason='continued'
                    WHERE job=? AND project=? AND owner=? AND generation=? AND state='watch'""",
                    (parent, *who, gen))
        db.execute("INSERT OR REPLACE INTO horizon_scans VALUES(?,?,?,?,?,?,?,?)",
                   (*who, gen, marker, *counts, now))
    if work:
        queue.wake[True].set()
    return bool(work)


def _mark(db, job, state, reason, delay=0, decision=None):
    now = int(time.time())
    db.execute("""UPDATE horizon_jobs SET state=?,reason=?,updated=?,due=?,decision=? WHERE job=?""",
               (state, reason, now, now+delay, _json(decision or {}), job["job"]))


def recover(db):
    db.execute("""UPDATE horizon_jobs SET state='failed',reason='interrupted',updated=?
                  WHERE state='running'""", (int(time.time()),))


def _reserve(queue):
    sql = f"""SELECT * FROM horizon_jobs WHERE state='queued' AND due<=?
        {policy.hold.READY} ORDER BY created,rowid LIMIT 1"""
    now = int(time.time())
    with queue.store.db() as db:
        if not db.execute(sql, (now,)).fetchone():
            return
    with queue.store.db(True) as db, local_scan():
        job = db.execute(sql, (now,)).fetchone()
        if not job or queue.stop.is_set():
            return
        who = job["project"], job["owner"]
        data = _resolve(db, who, queue, job)
        if not data:
            _mark(db, job, "stale", "authorization")
            return False
        model = queue.providers_for(who)["astra"]
        try:
            agent_policy.admit(db, who, job["job"], "astra", model.model, data[1])
        except agent_ledger.BudgetExceeded:
            if db.execute("SELECT 1 FROM agent_ledger WHERE job=?", (job["job"],)).fetchone():
                _mark(db, job, "failed", "interrupted")
            else:
                _mark(db, job, "queued", "budget", 300)
            return False
        _mark(db, job, "running", "")
        return dict(job), who, model, data


def batch(queue):
    """Only Astra arbitrates across batches. No database lock during the call."""
    work = _reserve(queue)
    if not work:
        return work is False
    job, who, model, (_, msg, rows, labels) = work
    started = time.monotonic()
    status, reason, usage, actual = "error", "model", {}, None
    try:
        reply = agent_models.complete("astra", model, msg)
        usage = reply.usage
        if reply.actual not in agent_models.VERSIONS["astra"]:
            raise agent_models.CallError("mismatch", usage=usage)
        actual = reply.actual
        decision = horizon_protocol.validate(reply.item, rows, labels)
        status, reason = "ok", ""
    except agent_models.CallError as exc:
        usage = exc.usage
        actual = exc.actual if exc.actual in agent_models.VERSIONS["astra"] else None
        if exc.code in ("auth", "unavailable", "rate", "timeout", "invalid", "mismatch"):
            reason = exc.code
        if reason in ("invalid", "mismatch"):
            status = "invalid"
    except ValueError:
        status, reason = "invalid", "evidence"
    except Exception as exc:
        LOG.warning("Cross-batch model call failed (%s)", type(exc).__name__)
    elapsed = round((time.monotonic()-started)*1000)
    with queue.store.db(True) as db:
        live = db.execute("SELECT 1 FROM horizon_jobs WHERE job=? AND state='running'", (job["job"],)).fetchone()
        if reason == "unavailable" and not usage and actual is None and managed_evidence.release_unsent(
                db, who, job["job"], "astra"):
            if live:
                _mark(db, job, "queued", reason, 300)
            return True
        agent_policy.finish(db, who, job["job"], "astra", status, usage, elapsed, actual, reason or None)
        if not live:
            return True
        if status != "ok":
            _mark(db, job, "failed", reason)
            if status == "error" or reason == "mismatch":
                db.execute("""UPDATE horizon_jobs SET due=? WHERE project=? AND owner=? AND state='queued'""",
                           (int(time.time())+300, *who))
            return True
    with queue.store.db(True) as db, local_scan():
        if not db.execute("SELECT 1 FROM horizon_jobs WHERE job=? AND state='running'", (job["job"],)).fetchone():
            return True
        if not _resolve(db, who, queue, job):
            _mark(db, job, "stale", "authorization")
        else:
            watch = decision["next"] in ("watch", "expand")
            serial = db.execute("""SELECT coalesce(max(rowid),0) FROM brain_runs
                WHERE project=? AND owner=? AND generation=? AND state='done'""",
                (*who, job["generation"])).fetchone()[0]
            if watch:
                db.execute("UPDATE horizon_jobs SET watermark=? WHERE job=?", (serial, job["job"]))
            _mark(db, job, "watch" if watch else "done", "waiting" if watch else "closed", decision=decision)
    queue.wake[False].set()
    return True


def view(db, who, queue, cards, plans, batches):
    """One verified snapshot powers counters, source links and directory filters."""
    gen = policy.generation(db, who)
    stats = dict(waiting=0, watching=0, done=0, failed=0, tokens=None)
    agenda, decisions = [], []
    clusters = 0
    if brain_loop.enabled(db, who):
        stats = horizon_store.stats(db, who, gen)
        scan_row = db.execute("""SELECT clusters FROM horizon_scans
            WHERE project=? AND owner=? AND generation=? AND signature=?""",
            (*who, gen, _marker(db, who, gen))).fetchone()
        clusters = scan_row[0] if scan_row else 0
        jobs = db.execute("""SELECT h.*,l.total_tokens FROM horizon_jobs h LEFT JOIN agent_ledger l
                ON l.project=h.project AND l.owner=h.owner AND l.provider='astra' AND l.job=h.job
                WHERE h.project=? AND h.owner=? AND h.generation=? AND h.state<>'stale'
                ORDER BY h.updated DESC,h.rowid DESC""", (*who, gen))
        for job in jobs.fetchall():
            refs = json.loads(job["refs"])
            if any(r["id"] not in cards or _ref(cards[r["id"]]) != r for r in refs):
                continue
            data = _resolve(db, who, queue, job, batches)
            if not data:
                continue
            _, _, rows, labels = data
            choice = {}
            if job["state"] in ("watch", "done"):
                try:
                    choice = horizon_protocol.validate(json.loads(job["decision"]), rows, labels)
                except ValueError:
                    continue
                if choice["action"] == "file":
                    decisions.append(dict(ids=[refs[i-1]["id"] for i in choice["sources"]],
                                          path=[labels[i-1] for i in choice["path"]]))
            agenda.append(dict(state=job["state"], goal=choice.get("goal", job["goal"]),
                action=choice.get("action", ""), next=choice.get("next", ""), depth=job["depth"],
                refs=refs, tokens=job["total_tokens"], updated=job["updated"]))
        # Token costs remain in the ledger after losing support. Do not count
        # a withdrawn goal as an active one or display its old source links.
        stats.update(watching=sum(a["state"] == "watch" for a in agenda),
                     done=sum(a["state"] == "done" for a in agenda))
    categories = horizon_taxonomy.apply(cards, plans, decisions)
    stats.update(scanned=len(cards), eligible=len(batches), batches=len(set(batches.values())),
                 clusters=clusters, categories=len(categories),
                 classified=len({r["id"] for c in categories for r in c["refs"]}))
    return dict(horizon=stats, agenda=agenda, categories=categories)
