"""One Shanghai-calendar review per consenting space on Recall's two existing workers.

Persist only the schedule, counts and normal managed-job locators. A partially
scanned day can be recomputed; its journal and queued jobs commit together.
"""
from datetime import datetime, timedelta
from itertools import combinations
import json
import time

import agent_policy
import agent_tools
import automation_policy as policy
import curator_search
import daily_evidence as proof
import daily_full
from file_guard import local_scan
import history_review
import managed_evidence
import managed_learning as managed
from memory import new_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS astra_daily_schedule(
 project TEXT NOT NULL,owner TEXT NOT NULL,hour INTEGER NOT NULL CHECK(hour BETWEEN 0 AND 23),
 binding TEXT NOT NULL,due INTEGER NOT NULL,version TEXT NOT NULL,PRIMARY KEY(project,owner)
);
CREATE TABLE IF NOT EXISTS astra_daily_runs(
 project TEXT NOT NULL,owner TEXT NOT NULL,day TEXT NOT NULL,generation INTEGER NOT NULL,
 checked INTEGER NOT NULL,watermark INTEGER NOT NULL,scanned INTEGER NOT NULL,changed INTEGER NOT NULL,
 conflicts INTEGER NOT NULL,eligible INTEGER NOT NULL,one_time INTEGER NOT NULL,
 previous INTEGER NOT NULL,jobs TEXT NOT NULL,
 PRIMARY KEY(project,owner,day)
);
CREATE TRIGGER IF NOT EXISTS astra_daily_forget AFTER DELETE ON members BEGIN
 DELETE FROM astra_daily_schedule WHERE project=OLD.project AND owner=OLD.user;
 DELETE FROM astra_daily_runs WHERE project=OLD.project AND owner=OLD.user;
END;
""" + daily_full.SCHEMA
DEFAULT_HOUR = 3


def _binding(db, who, queue):
    if not policy.allows(db, who, "global_cloud", provider="astra"):
        return None
    provider = queue.providers_for(who).get("astra")
    if not provider or provider.model != agent_tools.ASTRA:
        return None
    actual = policy.bindings(queue, who, ["astra"]).get("astra")
    return actual if actual and actual == json.loads(policy.record(db, who)["providers"]).get("astra") else None


def _setting(db, who):
    return db.execute("SELECT * FROM astra_daily_schedule WHERE project=? AND owner=?", who).fetchone()


def active(db, who, queue):
    if policy.hold.daily_paused(db, who) and not policy.hold.inspecting(db, who):
        return False
    row = _setting(db, who)
    return bool(row and row["binding"] == _binding(db, who, queue))


def settings(db, who, queue):
    row = _setting(db, who)
    binding = _binding(db, who, queue)
    paused = bool(row and policy.hold.daily_paused(db, who))
    # Keep a retained full-read grant visible while execution is stopped.
    with policy.hold.inspect_receipts(db, who):
        full_read = bool(daily_full.access(db, who, queue))
    return dict(enabled=bool(row), available=bool(binding), active=bool(row and row["binding"] == binding and not paused),
                paused=paused, full_read=full_read,
                hour=row["hour"] if row else DEFAULT_HOUR)


def _slot(now, hour):
    return datetime.fromtimestamp(now, agent_policy.SHANGHAI).replace(hour=hour, minute=0, second=0, microsecond=0)


def configure(db, who, queue, *, enabled, hour, now=None):
    if (not db.in_transaction or type(hour) is not int or not 0 <= hour <= 23
            or type(enabled) is not bool):
        raise ValueError("请指定每日整理时间")
    if not enabled:
        policy.hold.set_paused(db, who, daily=True, paused=False)
        db.execute("DELETE FROM astra_daily_schedule WHERE project=? AND owner=?", who)
        db.execute("""UPDATE managed_tasks SET state='cancelled',reason='policy',findings='[]',
             updated=strftime('%Y-%m-%dT%H:%M:%f+00:00','now') WHERE project=? AND owner=?
             AND trigger='daily' AND state IN ('queued','running')""", who)
        return
    binding = _binding(db, who, queue)
    if not binding:
        raise ValueError("智能托管需要已授权并绑定的 Astra")
    row = _setting(db, who)
    if row and row["hour"] == hour and row["binding"] == binding:
        return
    # Enabling after today's hour starts the initial scan now. An hour change
    # or a disable/enable pair cannot create a second run for this date.
    slot = _slot(time.time() if now is None else now, hour)
    if db.execute("SELECT 1 FROM astra_daily_runs WHERE project=? AND owner=? AND day=?",
                  (*who, slot.date().isoformat())).fetchone():
        slot += timedelta(days=1)
    db.execute("""INSERT INTO astra_daily_schedule VALUES(?,?,?,?,?,?)
               ON CONFLICT(project,owner) DO UPDATE SET hour=excluded.hour,binding=excluded.binding,
                   due=excluded.due,version=excluded.version""",
               (*who, hour, binding, int(slot.timestamp()), new_id()))


def _prior(db, who):
    """Unordered revisions. Avoid billed, ambiguous, reviewed and already planned pairs."""
    seen = set()
    for a, av, b, bv in db.execute("""SELECT a.note,a.revision,b.note,b.revision FROM managed_tasks t
        JOIN managed_refs a ON a.job=t.job AND a.position=0 LEFT JOIN managed_refs b ON b.job=t.job AND b.position=1
        WHERE t.project=? AND t.owner=? AND (t.provider<>'local' OR t.state IN
        ('rejected','undone','accepted','pending'))""", who):
        seen.add(frozenset(((a, av),)))
        if b is not None:
            seen.add(frozenset(((b, bv),)))
            seen.add(frozenset(((a, av), (b, bv))))
    for table in ("brain_runs", "horizon_jobs", "agent_jobs"):
        extra = " AND mode IN ('astra','flash','progressive')" if table == "agent_jobs" else ""
        for raw, in db.execute(f"SELECT refs FROM {table} WHERE project=? AND owner=?" + extra, who):
            refs = [(v["id"], v["revision"]) if isinstance(v, dict) else tuple(v) for v in json.loads(raw)]
            seen.update(frozenset((ref,)) for ref in refs)
            seen.update(frozenset(p) for p in combinations(refs, 2))
    return seen


def _pair_key(pair):
    return frozenset(tuple(agent_tools.ref(c)) for c in pair)


def _select(index, watermark):
    """Rank before dedup. Tomorrow's unchanged inputs cannot open a new pair
    merely because the previous best neighbor has already been compared."""
    rank = {"conflict": 0, "duplicate": 1, "timeline": 2, "neighbor": 3}
    choices = {}
    for uid, card in index.cards.items():
        for peer in curator_search.neighbors(index, card):
            pair = sorted((card, peer), key=lambda c: (c["event"]["occurred"], c["id"]))
            route = proof.route(pair)
            if not route:
                continue
            if uid not in choices or rank[route[2]] < rank[choices[uid][2][2]]:
                choices[uid] = (peer["id"], pair, route)
            if route[2] == "conflict":
                break
    offered = set()
    for uid, (peer, pair, route) in sorted(choices.items(), key=lambda item: rank[item[1][2][2]]):
        # A weak, one-way similarity from old material is not a daily task.
        if (route[2] == "neighbor" and choices.get(peer, (None,))[0] != uid
                and not any(c["event"]["seq"] > watermark and c["event"]["source"] != "historical"
                            for c in pair)):
            continue
        key = _pair_key(pair)
        if key not in offered:
            offered.add(key)
            yield pair, route


def _inventory(db, who, generation):
    watermark = db.execute("""SELECT coalesce(max(watermark),0) FROM astra_daily_runs
        WHERE project=? AND owner=?""", who).fetchone()[0]
    scanned, changed, latest = db.execute("""SELECT count(*),coalesce(sum(e.seq>?
        AND e.source<>'historical'),0),coalesce(max(e.seq),0) FROM notes n LEFT JOIN memory_events e
        ON n.id=e.note AND n.revision=e.revision AND n.project=e.project AND n.owner=e.owner
        WHERE n.project=? AND n.owner=? AND n.status='active' AND n.scope='private'""",
        (watermark, *who)).fetchone()
    conflicts = db.execute("""SELECT count(*) FROM managed_tasks WHERE project=? AND owner=?
        AND generation=? AND state='pending' AND route='conflict'""", (*who, generation)).fetchone()[0]
    once = db.execute("""SELECT count(*) FROM astra_full_jobs j JOIN json_each(j.refs) r JOIN notes n
        ON n.project=j.project AND n.owner=j.owner AND n.id=json_extract(r.value,'$[0]')
        AND n.revision=json_extract(r.value,'$[1]') AND n.scope='private' AND n.status='active'
        WHERE j.project=? AND j.owner=? AND j.generation=? AND j.state='done' AND j.signature GLOB ?""",
        (*who, generation, history_review.PREFIX+"*")).fetchone()[0]
    items = list(db.execute("""SELECT * FROM astra_full_jobs WHERE project=? AND owner=?
        AND generation=? AND state='done' AND signature NOT GLOB ? ORDER BY rowid""",
        (*who, generation, history_review.PREFIX+"*")))
    items.extend(dict(row) for row in db.execute("""SELECT e.* FROM memory_events e JOIN notes n
        ON e.note=n.id AND e.project=n.project AND e.owner=n.owner AND e.revision=n.revision
        WHERE e.project=? AND e.owner=? AND n.scope='private' AND n.status='active'
        AND e.source IN ('writer','learning') ORDER BY e.seq""", who))
    return watermark, (max(latest, watermark), scanned, changed, conflicts), once, items


def _scan(queue, setting, now):
    who = setting["project"], setting["owner"]
    slot = _slot(now, setting["hour"])
    if slot.timestamp() > now:
        slot -= timedelta(days=1)
    day = slot.date().isoformat()
    with queue.store.db() as db:
        db.execute("BEGIN")
        consent = daily_full.access(db,who,queue)
    if consent:
        yield from daily_full.scan(queue,setting,now,slot,consent)
        return
    with queue.store.db() as db:
        db.execute("BEGIN")
        generation = policy.generation(db, who)
        watermark, totals, once, items = _inventory(db, who, generation)
    cards = {}
    for start in range(0, len(items), 3):
        with queue.store.db() as db, local_scan():
            db.execute("BEGIN")
            if (not active(db, who, queue) or policy.generation(db, who) != generation
                    or _setting(db, who)["version"] != setting["version"]):
                return
            hints = managed_evidence.weights(db, who)
            for item in items[start:start+3]:
                for card, _ in proof.entries(db, who, queue, item, hints):
                    cards[card["id"]] = card
        yield
    with queue.store.db() as db, local_scan():
        db.execute("BEGIN")
        if not active(db, who, queue) or generation != policy.generation(db, who):
            return
        index = curator_search.build(db, queue.store, who, cards)
        seen = _prior(db, who)
        plans = []
        previous = 0
        nominated = set()
        for pair, route in _select(index, watermark):
            nominated.update(c["id"] for c in pair)
            if _pair_key(pair) in seen:
                previous += 1
                continue
            try:
                fingerprint = proof.message(pair, route[2])["fingerprint"]
            except agent_tools.Obsolete:
                continue
            plans.append((pair, route, fingerprint))
        # An isolated, confirmed revision may have missed both the ordinary
        # queue and the planner. Never repeat a previous or uncertain charge.
        for uid, card in index.cards.items():
            if (uid in nominated or card["event"]["source"] == "historical"
                    or _pair_key([card]) in seen):
                continue
            msg = managed._message(db, who, queue, "astra", "organize", [card], [card["span"]])
            if msg:
                plans.append(([card], ("astra", "organize", "semantic"), msg["fingerprint"]))
    yield
    with queue.store.db(True) as db:
        if (queue.stop.is_set() or not active(db, who, queue) or daily_full.access(db,who,queue)
                or generation != policy.generation(db, who)
                or dict(_setting(db, who)) != dict(setting)):
            return
        # Compare to a fresh receipt index inside the same lock as admission.
        current = _prior(db, who)
        jobs = []
        for pair, route, fingerprint in plans:
            if _pair_key(pair) in current:
                continue
            job = new_id()
            event = dict(pair[-1]["event"], generation=generation, trigger="daily")
            if managed._put(db, who, event, pair, [c["span"] for c in pair], route,
                            binding=fingerprint, job_id=job):
                jobs.append(job)
        db.execute("INSERT INTO astra_daily_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (*who, day, generation, now, *totals, len(index.cards), once, previous, json.dumps(jobs)))
        db.execute("UPDATE astra_daily_schedule SET due=? WHERE project=? AND owner=?",
                   (int((slot + timedelta(days=1)).timestamp()), *who))
    if jobs:
        queue.wake[True].set()


def tick(queue, *, now=None):
    """Yield to ordinary requests between short snapshots. No added service or timer."""
    if queue.stop.is_set():
        return False
    now = int(time.time() if now is None else now)
    iterator = getattr(queue, "_daily_scan", None)
    if iterator is None:
        if getattr(queue, "_daily_check", 0) > now:
            return False
        queue._daily_check = now + 15
        with queue.store.db() as db:
            setting = next((s for s in db.execute("""SELECT * FROM astra_daily_schedule
                WHERE due<=? ORDER BY due,rowid""", (now,))
                if active(db, (s["project"], s["owner"]), queue)), None)
        if not setting:
            return False
        iterator = queue._daily_scan = _scan(queue, setting, now)
    try:
        next(iterator)
    except StopIteration:
        queue._daily_scan = None
        queue._daily_check = 0
    except Exception:
        queue._daily_scan = None
        queue._daily_check = now + 60
        raise
    return True


def overview(db, who, queue):
    data = settings(db, who, queue)
    setting = _setting(db, who)
    data.update(next=setting["due"] if data["active"] else None, recent=[])
    for row in db.execute("""SELECT * FROM astra_daily_runs WHERE project=? AND owner=?
            ORDER BY day DESC LIMIT 7""", who):
        run = {k: row[k] for k in ("day", "checked", "scanned", "changed", "conflicts", "eligible",
                                   "one_time", "previous")}
        full = daily_full.summary(db,who,row)
        jobs = row["jobs"]
        if full:
            run["full"],run["scanned"],keys = full
            run.update(eligible=run["scanned"]-run["full"]["blocked"],one_time=0,previous=0)
            jobs = json.dumps(keys)
        run.update(jobs=len(json.loads(jobs)), states={}, reasons={}, calls=0, tokens=0, unknown=0)
        run["models"] = []
        for state, reason, status, tokens, model in db.execute("""SELECT t.state,t.reason,l.status,l.total_tokens,l.model
                FROM managed_tasks t JOIN json_each(?) j ON t.job=j.value
                LEFT JOIN agent_ledger l ON l.job=t.job AND l.project=t.project AND l.owner=t.owner
                    AND l.provider='astra' WHERE t.project=? AND t.owner=? AND t.trigger='daily'""",
                (jobs, *who)):
            run["states"][state] = run["states"].get(state, 0) + 1
            if state in ("failed","unknown","stale","cancelled") or reason in ("budget","unavailable"):
                run["reasons"][reason] = run["reasons"].get(reason, 0) + 1
            if model and model not in run["models"]:
                run["models"].append(model)
            if status and status != "running":
                run["calls"] += 1
                run["unknown"] += int(tokens is None)
                run["tokens"] += tokens or 0
        data["recent"].append(run)
    return data
