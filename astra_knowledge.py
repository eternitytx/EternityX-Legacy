"""Private, rebuildable directory over existing Astra analysis receipts.

The worker's transient cards contain only the authorised material needed to
compare sources. The published index contains paths, typed labels and revision
pointers, never copies of paragraphs. It is not input to a model or a grant.
"""
from collections import Counter
from datetime import date
import hashlib
import json
import re
import time

import agent_tools
import astra_full as full
import automation_policy as policy
import curator_store as storage
import managed_evidence as evidence
import managed_learning
import memory_events
from file_guard import local_context_tag, local_scan


def _scope(db, who, queue):
    if not queue or not policy.allows(db, who, "global_cloud", provider="astra"):
        return
    mode = policy.record(db, who)
    binding = policy.bindings(queue, who, ["astra"]).get("astra")
    if not binding or binding != json.loads(mode["providers"]).get("astra"):
        return
    gen, epoch = mode["generation"], storage.epoch(db, who)
    if not db.execute("""SELECT 1 FROM curator_runs WHERE project=? AND owner=? AND generation=?
            AND epoch=? AND EXISTS (SELECT 1 FROM astra_full_jobs
            WHERE project=? AND owner=? AND generation=? AND state='done')""",
            (*who, gen, epoch, *who, gen)).fetchone():
        return
    import project_discovery
    return (who, gen, epoch, binding, local_context_tag("astra-knowledge"),
            project_discovery.enabled(db, who))


def _stamp(db, who, scope, hints):
    """Bind the result to dependencies outside the catalog epoch as well.

    Includes direct receipt edits, dropped sources, changed route overrides,
    daily decisions and clock-based expiry. Only the digest survives the read.
    """
    if not scope:
        return
    import evolution
    out = hashlib.blake2b(digest_size=32)
    # Explicit validity windows can open or expire without a database write.
    day = evolution._now().astimezone(evolution.ZONE).date()
    out.update(repr((scope, day, sorted(hints.items()))).encode())
    # Every query is owner scoped. On idle queues this runs at most once per
    # minute; it never runs on the fast automatic recall path.
    queries = (
        "SELECT * FROM astra_full_jobs WHERE project=? AND owner=?",
        """SELECT a.* FROM astra_owner_requests a JOIN astra_full_jobs j USING(job)
           WHERE j.project=? AND j.owner=?""",
        """SELECT f.* FROM astra_owner_followups f JOIN astra_full_jobs j USING(job)
           WHERE j.project=? AND j.owner=?""",
        """SELECT l.job,l.status,l.model,d.returned_model,d.diagnostic FROM agent_ledger l
           LEFT JOIN agent_dispatch d ON d.job=l.job AND d.provider=l.provider
           WHERE l.project=? AND l.owner=? AND l.provider='astra'
           AND NOT EXISTS(SELECT 1 FROM astra_semantic_jobs s WHERE s.job=l.job)
           AND NOT EXISTS(SELECT 1 FROM managed_tasks t WHERE t.job=l.job
                          AND t.route IN ('daily_full','daily_map') AND t.state IN ('queued','running'))
           ORDER BY l.seq""",
        """SELECT t.job,t.generation,t.trigger,t.state,t.findings,t.binding,t.route,r.* FROM managed_tasks t
           LEFT JOIN managed_refs r USING(job) WHERE t.project=? AND t.owner=?
           AND t.route NOT IN ('daily_full','daily_map')""",
        """SELECT a.*,s.binding FROM astra_daily_access a JOIN astra_daily_schedule s USING(project,owner)
           WHERE a.project=? AND a.owner=?""",
        "SELECT * FROM astra_daily_books WHERE project=? AND owner=?",
        "SELECT topic,provider,binding,state FROM project_briefs WHERE project=? AND owner=?",
        "SELECT note,revision,event,plan FROM curator_plans WHERE project=? AND owner=?",
        "SELECT note,revision,topic,decision FROM discovery_index WHERE project=? AND owner=?",
        "SELECT note,revision FROM catalog_exclusions WHERE project=? AND owner=?",
        """SELECT id,note,revision,op,subject,origin,reason,failure FROM learn_events
           WHERE project=? AND owner=? AND note IS NOT NULL ORDER BY id""",
        "SELECT mode,providers,sources FROM automation_modes WHERE project=? AND owner=?",
        """SELECT e.*,n.kind,n.scope,n.status,n.title,n.body,n.client,n.origin,n.created,n.updated,
           n.idem,n.related,p.payload FROM memory_events e JOIN notes n ON n.id=e.note
           AND n.owner=e.owner AND n.project=e.project AND n.revision=e.revision
           LEFT JOIN project_records p ON p.note=n.id AND p.revision=n.revision
           WHERE e.project=? AND e.owner=?""",
        """SELECT r.note,r.revision,r.actor,r.record FROM revisions r JOIN notes n ON n.id=r.note
           WHERE n.project=? AND n.owner=? AND EXISTS
           (SELECT 1 FROM memory_events e WHERE e.note=n.id AND e.source='historical')""",
        """SELECT id,key_id,source_hash,source_date,modified,scope,lane,title,body,note_id,canonical,flags
           FROM sources WHERE project=? AND owner=? AND lane IN ('memory','prior')""",
    )
    for sql in queries:
        out.update(b"\0")
        for row in db.execute(sql, who):
            out.update(repr(tuple(row)).encode())
    # Current learning eligibility can change with the clock or a pairing.
    # Neither a previous digest nor a historical grant vouches for this lane.
    import catalog_source
    for row in db.execute("""SELECT e.* FROM curator_plans p JOIN memory_events e
            ON p.event=e.id AND p.project=e.project AND p.owner=e.owner
            WHERE p.project=? AND p.owner=? AND e.source='learning' ORDER BY e.seq""", who):
        out.update(repr((row["id"], catalog_source.eligible(db, who, dict(row)),
                         policy.paired(db, who, row["client"]))).encode())
    return out.digest()


def _studio_key(db, who, queue):
    """Extra inputs to the Studio projection beyond the live Astra stamp."""
    digest = hashlib.blake2b(digest_size=32)
    digest.update(repr(policy.bindings(queue, who, ["astra", "flash"])).encode())
    for table in ("brain_runs", "history_channels", "horizon_jobs", "horizon_scans"):
        digest.update(table.encode())
        for row in db.execute(f"SELECT rowid,* FROM {table} WHERE project=? AND owner=? ORDER BY rowid", who):
            digest.update(repr(tuple(row)).encode())
    for row in db.execute("""SELECT l.job,l.total_tokens FROM agent_ledger l
            JOIN horizon_jobs h ON h.job=l.job
            WHERE l.project=? AND l.owner=? AND l.provider='astra' ORDER BY l.seq""", who):
        digest.update(repr(tuple(row)).encode())
    return digest.digest()


def _label(outcome, row):
    """Re-check all offsets. A model's free text is never a category or a quote."""
    if (not isinstance(outcome, list) or len(outcome) != 6 + int("masks" in row)
            or any(type(x) is not int or x < 0 for x in outcome)):
        return
    domain, role, period, n, pos, size, *applies = outcome
    parts = row["paragraphs"]
    if (not n or n > len(parts) or domain >= len(full.DOMAINS) or role >= len(full.ROLES)
            or period >= len(full.TIMES) or applies and applies[0] >= len(full.APPLIES)):
        return
    quote = parts[n-1].strip()
    if not quote:
        return
    subject = "".join(parts)[pos:pos+size]
    if (len(subject) != size or not re.fullmatch(r"[a-zA-Z一-鿿0-9][-a-zA-Z一-鿿0-9 ]{1,15}", subject)
            or re.search(r"\d{5}", subject) or subject not in quote or agent_tools.local_only(subject)):
        subject = ""
    return dict(domain=full.DOMAINS[domain], role=full.ROLES[role], period=full.TIMES[period],
                applies=full.APPLIES[applies[0]] if applies else "", evidence=n,
                subject=subject, quote=quote, lifecycle=row.get("lifecycle", ""),
                **{key: bool(row.get(key)) for key in ("project_route","reconciled","isolated","masked")})


def _batch(db, who, queue, job, hints, stats):
    grant = full._request(db, job)
    dispatch = full._active_dispatch(db, who, job, grant)
    attempts = full._attempts(db, who, dispatch) if dispatch else []
    if (not attempts or attempts[-1]["status"] != "ok" or attempts[-1]["model"] != agent_tools.ASTRA
            or attempts[-1]["returned_model"] != agent_tools.ASTRA):
        return
    refs = json.loads(job["refs"])
    output = json.loads(job["result"])
    if not isinstance(output, list) or len(output) != len(refs):
        return
    rows = full._live(db, who, queue, job, hints)
    if not rows or len(rows) != len(refs):
        return
    import daily_evidence
    plannable = daily_evidence.plannable(db, who, queue, job, rows, grant)
    for (uid, revision), row, result in zip(refs, rows, output, strict=True):
        stats["analyzed"] += 1
        semantic = _label(result, row)
        if not semantic:
            stats["unsupported"] += 1
            if isinstance(result, list) and len(result) > 3 and result[3] == 0:
                stats["no_evidence"] += 1
            continue
        if (semantic["lifecycle"] in ("expired","core") or hints.get(uid, 1) <= 0
                or semantic["period"] == "已废弃"):
            stats["protected"] += 1
            continue
        event = memory_events.lookup(db, who, uid, revision)
        note = event and memory_events.read(db, who, event)
        if not note or note["scope"] != "private" or note["status"] != "active":
            continue
        # An ambiguous branch can support only isolated private classification.
        branch = evidence.branch(note)
        if branch is None:
            semantic["isolated"] = True
        src = db.execute("""SELECT s.key_id,s.source_date,d.topic,d.decision FROM sources s
            LEFT JOIN discovery_index d ON d.project=s.project AND d.owner=s.owner AND d.note=s.note_id
                AND d.revision=?
            WHERE s.project=? AND s.owner=? AND s.note_id=? AND s.lane='memory'
            AND s.scope='private'""", (revision,*who,uid)).fetchone()
        if not src:
            continue
        try:
            day = date.fromisoformat(src["source_date"]).isoformat()
        except (TypeError, ValueError):
            day = ""
        review = grant["purpose"] if grant else ""
        semantic.update(review=review, plannable=uid in plannable,
                        project_hint=(src["topic"] or "") if not src["decision"] else "",
                        branch_verified=branch is not None,
                        local_only=bool(review == "review" or semantic["project_route"]
                        or semantic["isolated"] or semantic["reconciled"]),
                        origin_id=hashlib.sha256(src["key_id"].encode()).hexdigest(), source_date=day)
        # Studio already holds the visible private version. Keep a locator to
        # one short, intact sentence, never a cached copy or a masked offset.
        quote = semantic["quote"]
        if (not semantic["local_only"] and not semantic["masked"] and quote.isprintable()
                and len(quote) <= 156 and note["body"].count(quote) == 1):
            start = note["body"].index(quote)
            semantic["span"] = [start, start+len(quote), len(note["body"])]
        yield dict(id=uid, revision=revision, title=row["title"], body=semantic["quote"],
                   decision=src["decision"] or "",
                   event=event, kind=note["kind"], metadata=False, record=None, topic="",
                   explicit=False, project_keys=[], bucket=note["kind"], branch=branch or "", astra=semantic)


def _daily(db, who, queue, task, hints):
    refs = [dict(id=r[0], revision=r[1]) for r in db.execute(
        "SELECT note,revision FROM managed_refs WHERE job=? ORDER BY position", (task["job"],))]
    if len(refs) != 2:
        return
    if task["state"] in ("pending", "accepted"):
        try:
            notes, _, _ = managed_learning._inputs(db, who, queue, task, hints=hints)
        except agent_tools.Obsolete:
            return
        if not evidence.render(json.loads(task["findings"]), notes):
            return
    return dict(job=task["job"], route=task["route"], state=task["state"], refs=refs)


def _read(db, who, queue, scope, hints, items, stats, reviews):
    for kind, key in items:
        if kind == "receipt":
            job = db.execute("""SELECT * FROM astra_full_jobs
                WHERE project=? AND owner=? AND job=? AND generation=? AND state='done'""",
                (*who, key, scope[1])).fetchone()
            if job:
                yield from _batch(db, who, queue, job, hints, stats)
        else:
            row = db.execute("""SELECT * FROM managed_tasks WHERE project=? AND owner=? AND job=?
                AND generation=? AND trigger='daily' AND provider='astra'
                AND state IN ('pending','accepted','rejected','undone')""", (*who,key,scope[1])).fetchone()
            review = row and _daily(db, who, queue, row, hints)
            if review:
                reviews.append(review)


def learning_proof(db, who, card):
    """Only for cards already verified by curator_source.load in this snapshot."""
    import learn_cycle
    e = card["event"]
    if card.get("metadata") or e["source"] != "learning":
        return
    row = db.execute("""SELECT op,subject,origin,reason FROM learn_events
        WHERE project=? AND owner=? AND id=? AND client=? AND note=? AND revision=?
        AND origin='user' AND failure=''""", (*who, e["source_event"],e["client"],card["id"],card["revision"])).fetchone()
    if row:
        card["learning"] = dict(origin=row["origin"], op=row["op"], subject=row["subject"],
                                approved=row["reason"].startswith(learn_cycle.APPROVED))


def _learning_refs(cards, plans):
    """No new subject or topic is indexed. Only verified fact chains use these pointers."""
    import semantic_map
    return {uid:dict(revision=c["revision"], branch=c["branch"], lookup=True)
            for uid,c in cards.items() if c.get("learning") and semantic_map._available(c, plans[uid])}


def _inputs(db, who, scope, hints, cards):
    import curator_source
    plans = {}
    for row in db.execute("""SELECT note,revision,plan FROM curator_plans
            WHERE project=? AND owner=? AND generation=?""", (*who, scope[1])):
        uid = row["note"]
        plan = json.loads(row["plan"])
        if uid in cards:
            plans[uid] = dict(plan, metadata=False)
        elif not plan["metadata"]:
            event = memory_events.lookup(db, who, uid, row["revision"])
            if event and event["source"] != "historical":
                current = curator_source.load(db, who, event, hints)
                if current and not current["metadata"]:
                    learning_proof(db, who, current)
                    cards[uid], plans[uid] = current, plan
    for uid in cards:
        plans.setdefault(uid, dict(project=None, metadata=False, paths=[], themes=[],
                                   supports=[], steps=["history"], model="skip"))
    return plans


def _link(cards, plans):
    import astra_projects
    links = {}
    proposals, alternatives = astra_projects.discover_with_candidates(cards, plans)
    for uid, proposal in proposals.items():
        previous = plans[uid].get("project") or {}
        if (previous.get("state") == "linked" or previous.get("name", proposal["name"]) != proposal["name"]
                or proposal["state"] not in ("candidate","linked")):
            continue
        peers = list(dict.fromkeys(k for k in proposal["supports"] if k != uid))
        if ((not peers and proposal["state"] == "linked") or
                any(k not in cards or cards[k]["branch"] != cards[uid]["branch"] for k in peers)):
            continue
        links[uid] = dict(proposal, supports=peers, auto=True)
    for uid, project in links.items():
        plans[uid]["project"] = project
    return links, alternatives


def _compile(cards, plans, discover, reviews, stats, *, vectors=None):
    import astra_evolution
    import astra_taxonomy
    import curator_dossiers
    routes = astra_taxonomy.routes(cards, plans)
    # Only closed vocabulary is safe for a source whose free-text fragments
    # fail the stricter directory name checks. Never take a subject from it.
    open_ids = {uid for uid, paths in routes.items() if paths}
    for uid, card in cards.items():
        if uid in open_ids or not card.get("astra"):
            continue
        tag = card["astra"]
        if astra_taxonomy.closed_eligible(card, plans[uid]):
            routes[uid] = [["知识分类", tag["domain"]], ["历史资料", "原文性质", tag["role"]],
                           ["历史资料", "原文时效", tag["period"]]]
            if tag["applies"]:
                routes[uid].append(["资料用途", tag["applies"]])
    live = {uid: c for uid,c in cards.items() if not c.get("astra") or uid in open_ids}
    original = {uid:p.get("project") for uid,p in plans.items()}
    links, alternatives = _link(live, plans) if discover else ({}, {})
    if links:
        grouped = astra_taxonomy.routes(live, plans)
        routes.update({uid:paths for uid,paths in grouped.items() if paths})
    comparisons = dict(live)
    for review in reviews:
        for ref in review["refs"]:
            uid = ref["id"]
            if uid not in live and uid in cards and routes.get(uid):
                # The daily decision has its own proof. No unrestricted text
                # mining or subject labels on a closed-vocabulary record.
                c = cards[uid]
                comparisons[uid] = dict(c, astra=dict(c["astra"], subject="", labels_only=True))
    evolution = astra_evolution.build(comparisons, plans, reviews=reviews)
    entries, domains = {}, Counter()
    for uid, card in cards.items():
        semantic = card.get("astra")
        if not semantic or not routes.get(uid):
            continue
        label = {key:semantic[key] for key in ("domain", "role", "period", "applies",
                 "subject", "source_date", "evidence", "masked", "local_only")}
        if uid not in open_ids:
            label.update(subject="", labels_only=True)
        domains[label["domain"]] += 1
        paths = routes[uid]
        # Orthogonal navigation by domain and role is always available even
        # when there is no independently repeated, safe subject to name.
        paths.append(["知识分类",label["domain"],"按性质",label["role"]])
        project = plans[uid].get("project")
        if project and project["state"] == "linked" and discover and uid in open_ids:
            paths.append(["项目", project["name"], "历史资料", label["role"]])
        entries[uid] = dict(revision=card["revision"], event=card["event"]["id"],
                            kind=card["kind"], branch=card["branch"] if uid in open_ids else "",
                            astra=label, paths=paths, link=links.get(uid),
                            project=project if discover and uid in open_ids and project
                            and project["state"]=="linked" else None)
    # A client can explicitly request a directory of already readable notes.
    # Rebuild the corroboration pool without isolated, masked or review-only
    # sources so that even a shared directory name cannot disclose them.
    eligible = {uid:live[uid] for uid,x in entries.items() if uid in live and
                not x["astra"]["local_only"] and not x["astra"]["masked"] and
                x["astra"]["role"] != "待核实" and x["astra"]["period"] != "需复核"}
    client_routes = astra_taxonomy.routes(eligible, plans)
    for uid, choices in client_routes.items():
        entry = entries[uid]
        safe = [p for p in choices if p and p[0] == "知识分类" and p in entry["paths"]]
        if choices:
            safe.append(["知识分类",entry["astra"]["domain"],"按性质",entry["astra"]["role"]])
        project = entry["project"]
        if project and all(k in eligible for k in project["supports"]):
            safe.append(["项目档案",project["name"]])
        entry["lookup"] = safe
    profiles = [p for p in curator_dossiers.project_profiles(live, plans)
                if p.get("historical")] if discover else []
    for profile in profiles:
        for ref in profile["evidence"]:
            proof = cards[ref["id"]].get("astra",{})
            if proof.get("span"):
                ref["span"] = proof["span"]
            if proof:
                ref.update(role=proof["role"],period=proof["period"])
    import semantic_map
    proposals = semantic_map.propose(live, plans, profiles, alternatives, vectors or {}, reviews,
                                     discovery=discover, original=original)
    stats = dict(stats)
    stats.update(facts=len(evolution.get("facts", [])),
                 workstreams=sum(len(p.get("workstreams", ())) for p in profiles),
                 ambiguous=len(alternatives))
    stats.update(indexed=len(entries), domains=len(domains), domain_counts=dict(domains), profiles=len(profiles),
                 discovered=len({(v["name"],cards[k]["branch"]) for k,v in links.items()
                                 if v["state"] == "linked" and k in entries}),
                 relations=len(evolution["edges"]), timelines=len(evolution["timelines"]),
                 pending=sum(e["status"] == "pending" for e in evolution["edges"]),
                 labels_only=sum(uid not in open_ids for uid in entries),
                 deferred=sum(bool(c.get("astra")) and uid not in entries for uid,c in cards.items()),
                 refined=sum(any(p[0] == "知识分类" and len(p)>2 and p[2]!="按性质"
                                 for p in x["paths"]) for x in entries.values()))
    for key in ("protected","unsupported","no_evidence","analyzed"):
        stats.setdefault(key,0)
    return dict(entries=entries, learned=_learning_refs(live,plans), profiles=profiles,
                evolution=evolution, stats=dict(stats), proposals=proposals,
                built=int(time.time()), discovery=discover)


def _build(queue, who, scope, stamp):
    with queue.store.db() as db, local_scan():
        db.execute("BEGIN")
        if scope != _scope(db, who, queue):
            return
        todo = list(db.execute("""SELECT 'receipt',job FROM astra_full_jobs
            WHERE project=? AND owner=? AND generation=? AND state='done'
            UNION ALL SELECT 'daily',job FROM managed_tasks
            WHERE project=? AND owner=? AND generation=? AND trigger='daily'
            AND provider='astra' AND state IN ('pending','accepted','rejected','undone')""",
            (*who,scope[1],*who,scope[1])))
        hints = evidence.weights(db, who)
    cards, stats, reviews = {}, Counter(), []
    for start in range(0, len(todo), 6):
        with queue.store.db() as db, local_scan():
            db.execute("BEGIN")
            if scope != _scope(db, who, queue):
                return
            for card in _read(db, who, queue, scope, hints, todo[start:start+6], stats, reviews):
                cards.setdefault(card["id"], card)
        yield
    with queue.store.db() as db, local_scan():
        db.execute("BEGIN")
        if scope != _scope(db, who, queue):
            return
        plans = _inputs(db, who, scope, hints, cards)
        import curator_search
        vectors = curator_search._vectors(db, queue.store, cards)
    with local_scan():
        if local_context_tag("astra-knowledge") != scope[4]:
            return
        result = _compile(cards, plans, scope[-1], reviews, stats, vectors=vectors)
    # No transaction or credentials held across worker yields. Publish the
    # complete graph together or drop it if any source changed while scanning.
    with queue.store.db() as db, local_scan():
        db.execute("BEGIN")
        if (scope != _scope(db, who, queue)
                or stamp != _stamp(db, who, scope, evidence.weights(db, who))):
            return
    queue._astra_indexes[who] = (stamp, result)
    yield
    _prepare_studio(queue, who, scope, stamp, result)


def _prepare_studio(queue, who, scope, stamp, result):
    """Build the display outside a long transaction. Never pin a search commit.

    A concurrent commit invalidates this attempt even if both stamps still
    match. Only the short final check needs to hold a SQLite read lock.
    """
    import curator

    with queue.store.db() as db, local_scan():
        db.execute("PRAGMA query_only=ON")
        version = db.execute("PRAGMA data_version").fetchone()[0]
        if scope != _scope(db, who, queue):
            return
        key = _studio_key(db, who, queue)
        prepared = curator.prepare_studio(db, who, queue, result)
        db.execute("BEGIN")
        if (queue.stop.is_set() or scope != _scope(db, who, queue)
                or version != db.execute("PRAGMA data_version").fetchone()[0]
                or stamp != _stamp(db, who, scope, evidence.weights(db, who))
                or key != _studio_key(db, who, queue)):
            return
    queue._astra_indexes[who] = (stamp, dict(result, studio=(key, prepared)))
    # Dispatch only once the owner can inspect and act on this exact index.
    queue._semantic_check = 0
    if hasattr(queue, "wake"):
        queue.wake[True].set()


def _refresh_studio(queue, who, scope, stamp, result):
    # Do not begin reconstruction until the selector's snapshot is closed.
    yield
    _prepare_studio(queue, who, scope, stamp, result)


def tick(queue, *, now=None):
    """Use the existing local worker. No new service, model calls or durable grants."""
    if queue.stop.is_set():
        return False
    now = time.monotonic() if now is None else now
    it = getattr(queue, "_astra_build", None)
    if it is None:
        if getattr(queue, "_astra_check", 0) > now:
            return False
        queue._astra_check = now + 45
        cache = getattr(queue, "_astra_indexes", {})
        with queue.store.db() as db, local_scan():
            db.execute("BEGIN")
            targets = policy.targets(db)
            queue._astra_indexes = {k:v for k,v in cache.items() if k in targets}
            for who in targets:
                scope = _scope(db, who, queue)
                if not scope:
                    queue._astra_indexes.pop(who, None)
                    continue
                stamp = _stamp(db, who, scope, evidence.weights(db, who))
                if who in cache and cache[who][0] == stamp:
                    result = cache[who][1]
                    prepared = result.get("studio")
                    if prepared and prepared[0] == _studio_key(db, who, queue):
                        continue
                    it = _refresh_studio(queue, who, scope, stamp, result)
                    break
                queue._astra_indexes.pop(who, None)
                it = _build(queue, who, scope, stamp)
                break
        if it is None:
            return False
    queue._astra_build = None
    try:
        next(it)
    except StopIteration:
        queue._astra_check = 0
    else:
        queue._astra_build = it
    return True


def current(db, who, queue, *, hints=None):
    """A stale view is unavailable immediately, even before the next tick."""
    if not queue:
        return
    with local_scan():
        scope = _scope(db, who, queue)
        if not scope:
            return
        cached = getattr(queue, "_astra_indexes", {}).get(who)
        if cached and cached[0] == _stamp(db, who, scope, hints if hints is not None else evidence.weights(db, who)):
            return cached[1]
        queue._astra_check = 0
        return {"building": True}


class Directory:
    """Manual, exact path selection. SQL permissions still gate every vector."""
    def __init__(self, db, actor, queue, query, branch):
        import project_evidence
        self.priority = {}
        path = tuple(x.strip().casefold() for x in query.split("/"))
        if (not queue or not actor.get("id") or not project_evidence.authorized(db, actor)
                or not all(path) or not 2 <= len(path) <= 8):
            return
        who = actor["project"], actor["user"]
        data = current(db, who, queue)
        if not data and path[0] == "事实演化" and len(path) <= 3:
            # A new local-only space may have no historical model receipts.
            # Explicit history requests can still follow verified user edits.
            import curator
            details = {}
            cards, plans = curator.materialized(db,who,details=details)
            data = dict(learned=_learning_refs(cards,plans), evolution=details.get("evolution",{}))
        if not data:
            return
        import semantic_store
        selected_ids = semantic_store.lookup(db, who, queue, data, path, branch)
        selected = []
        for uid, entry in data.get("learned",{}).items():
            if uid in selected_ids and entry["branch"] == branch:
                selected.append(("",uid,entry["revision"]))
        for uid, entry in data.get("entries", {}).items():
            if entry["branch"] != branch:
                continue
            if uid in selected_ids or any(tuple(x.casefold() for x in p[:len(path)]) == path
                                          for p in entry.get("lookup", ())):
                selected.append((entry["astra"]["source_date"],uid,entry["revision"]))
        for _, uid, rev in sorted(selected, reverse=True):
            self.priority[uid] = rev

    def restrict(self, allowed):
        sql, args = allowed
        return (sql + """ AND n.scope='private' AND n.id IN
                 (SELECT key FROM json_each(?) WHERE value=n.revision)""",
                (*args, json.dumps(self.priority)))

    def __call__(self, hit):
        return hit[1] in self.priority


def studio(db, who, queue, details):
    """A presentation is never visible to inference, automatic injection or model inputs."""
    result = current(db, who, queue)
    if not result:
        return None
    if not result.get("building"):
        import semantic_store
        details["semantics"] = semantic_store.view(db, who, queue, result)
    prepared = result.get("studio")
    if prepared and prepared[0] == _studio_key(db, who, queue):
        cards, plans, extra = prepared[1]
        details.update(extra)
        return cards, plans
    # A cold process or changed inputs must not force an interactive reader
    # to rescan the history. Display only the still-verified Astra entries.
    queue._astra_check = 0
    cards, plans = {}, {}
    overlay(db, who, cards, plans, result, details)
    return cards, plans


def overlay(db, who, cards, plans, result, details):
    """Last pass on the private Studio path, strictly after all model-facing consumers."""
    if result.get("building"):
        details["knowledge"] = result
        return
    details["knowledge"] = dict(result["stats"], built=result["built"], discovery=result["discovery"])
    details["evolution"] = result["evolution"]
    details["archives"] = result["profiles"]
    for uid, entry in result["entries"].items():
        event = memory_events.lookup(db, who, uid, entry["revision"])
        if not event or event["id"] != entry["event"]:
            continue
        item = plans.setdefault(uid, dict(project=None, metadata=False, themes=[], paths=[],
                                           supports=[], steps=["history"], model="skip"))
        if uid not in cards:
            cards[uid] = dict(id=uid, revision=entry["revision"], branch=entry["branch"],
                              kind=entry["kind"], event=event, metadata=True,
                              explicit=False, record=None, topic="", body="", title="", bucket="")
        cards[uid]["analysis"] = entry["astra"]
        for path in entry["paths"]:
            if path not in item["paths"]:
                item["paths"].append(path)
        item["steps"].append("semantic")
        project, prior = entry["link"], item.get("project") or {}
        if project and prior.get("state") != "linked" and prior.get("name", project["name"]) == project["name"]:
            item["project"] = project
            item["steps"].append("link" if project["state"] == "linked" else "candidate")
            for peer in project["supports"]:
                target = result["entries"].get(peer) or cards.get(peer)
                if target:
                    ref = dict(id=peer, revision=target["revision"])
                    if ref not in item["supports"]:
                        item["supports"].append(ref)
