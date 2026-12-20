"""Evidence-driven private organization. Only locators and decisions survive a pass."""
from collections import defaultdict
import json
import time

import automation_policy as policy
import astra_knowledge
import auto_catalog
import brain_loop
import horizon_loop
import history_index
import curator_graph as graph
import curator_models
import curator_discovery
import curator_filing
import curator_dossiers
import curator_search as search
import curator_source as source
import curator_store as storage
import managed_evidence
import memory_events
from file_guard import local_scan, local_context_tag

SCHEMA = """
CREATE TABLE IF NOT EXISTS curator_runs(
 project TEXT NOT NULL, owner TEXT NOT NULL, generation INTEGER NOT NULL,
 epoch INTEGER NOT NULL, updated INTEGER NOT NULL, scanned INTEGER NOT NULL,
 PRIMARY KEY(project,owner)
);
-- Revisit the pre-directory projection once. Leave the evidence and model ledger alone.
DELETE FROM curator_runs WHERE EXISTS (
    SELECT 1 FROM curator_plans p WHERE p.project=curator_runs.project AND p.owner=curator_runs.owner
    AND json_type(p.plan,'$.paths') IS NULL
);
CREATE TRIGGER IF NOT EXISTS curator_run_stop AFTER DELETE ON automation_modes BEGIN
 DELETE FROM curator_runs WHERE project=OLD.project AND owner=OLD.owner;
END;
CREATE TRIGGER IF NOT EXISTS curator_run_reset AFTER UPDATE ON automation_modes BEGIN
 DELETE FROM curator_runs WHERE project=OLD.project AND owner=OLD.owner;
END;
"""
LABELS = {
    "semantic": "按 Astra 原文证据归库",
    "history": "按历史资料核对主题",
    "cluster": "汇合独立项目证据", "file": "按专题归库",
    "inspect": "核对来源与项目", "alias": "查找项目全名与别名", "topics": "提取专题", "search": "检索近邻",
    "widen": "扩大证据范围", "follow": "沿线索复查", "compare": "对照相关版本",
    "link": "关联项目", "candidate": "保留项目候选", "keep": "保留原分类",
    "hold": "暂缓归属", "review": "交由本人核对",
}
MODELS = {
    "skip": "本地整理", "queued": "已提交模型复核", "pending": "建议待审核",
    "accepted": "已采纳关联", "declined": "已排除建议", "unavailable": "未取得有效结论",
    "conflict": "冲突待核对",
}
_STATES = ("linked", "candidate")
_BATCH = 24


def _ref(card):
    return dict(id=card["id"], revision=card["revision"])


def _consider(card, peers):
    """Prefer an existing assignment. Reconsider ambiguity only using direct evidence."""
    if card["bucket"] == "review":
        return None
    result = graph.project(card, peers)
    if not result:
        return None
    ids = {p["id"] for p in peers}
    if (result["state"] not in _STATES or not result["name"]
            or not set(result["supports"]) <= ids):
        return None
    return result


def _linked(project):
    return project and project["state"] == "linked"


def plan(index, card, anchors):
    """Choose the next read from the evidence already returned. No model can grant a tool."""
    steps, peers = ["inspect"], {}
    themes = graph.facets(card)
    if themes:
        steps.append("topics")
    if card["bucket"] == "review":
        return steps + ["hold"], themes, None, []
    project = _consider(card, [])
    # A corroborated project still benefits from comparison when its decision changes.
    if not _linked(project) or card["kind"] == "decision" or card["revision"] > 1:
        refs = graph.references(anchors, card)
        if refs:
            steps.append("alias")
            peers.update((p["id"], p) for p in refs)
            project = _consider(card, refs)
        actions = ["search"]
        while actions:
            action = actions.pop()
            steps.append(action)
            pivot = next(iter(peers.values())) if action == "follow" else card
            previous = len(peers)
            for peer in search.neighbors(index, pivot, wide=action == "widen"):
                if (peer["id"] == card["id"] or peer["branch"] != card["branch"]
                        or peer["bucket"] == "review"):
                    continue
                if (card["explicit"] and peer["explicit"] and card["topic"] and peer["topic"]
                        and card["topic"] != peer["topic"]):
                    continue
                peers[peer["id"]] = peer
            if len(peers) != previous:
                # A second hop can nominate a candidate, never certify it by transitivity.
                proposal = _consider(card, list(peers.values()))
                if action == "follow" and _linked(proposal):
                    proposal = dict(proposal, state="candidate", reason="间接线索需要核对")
                if not _linked(project):
                    project = proposal
            if _linked(project):
                break
            if action == "search":
                actions.append("widen")
            elif action == "widen" and peers and not project:
                actions.append("follow")
    return steps, themes, project, list(peers.values())


def _enrich(cards, plans):
    """Build the private projection. Inferences cannot bootstrap their own evidence."""
    discovered = curator_discovery.discover(cards, plans)
    for uid, project in discovered.items():
        item = plans[uid]
        if (_linked(item["project"]) or item["model"] in ("declined", "conflict")
                or "hold" in item["steps"] or project["state"] not in _STATES):
            continue
        card = cards[uid]
        supports = list(dict.fromkeys(k for k in project["supports"] if k != uid))
        if any(k not in cards or cards[k]["branch"] != card["branch"] for k in supports):
            continue
        if _linked(project) and (card["metadata"] or not any(not cards[k]["metadata"] for k in supports)):
            continue
        item["prior"] = item["project"]
        item["project"] = dict(project, supports=supports, auto=True)
        item["steps"].append("cluster")
        for key in supports:
            ref = _ref(cards[key])
            if ref not in item["supports"]:
                item["supports"].append(ref)
    paths = curator_filing.routes(cards, plans)
    for uid, item in plans.items():
        item["paths"] = paths.get(uid, [])
        if item["paths"]:
            item["steps"].append("file")


def _work(db, who, now):
    row = db.execute("SELECT * FROM curator_runs WHERE project=? AND owner=?", who).fetchone()
    generation, epoch = policy.generation(db, who), storage.epoch(db, who)
    if (not row or generation != row["generation"] or epoch != row["epoch"]
            or now - row["updated"] >= 86400):
        return generation, epoch


def _valid(db, who, generation, epoch):
    return (auto_catalog.enabled(db, who) and policy.generation(db, who) == generation
            and epoch == storage.epoch(db, who))


def _choose(queue):
    with queue.store.db() as db:
        db.execute("BEGIN")
        spaces = policy.targets(db)
        if not spaces:
            return
        start = getattr(queue, "_curator_pos", 0) % len(spaces)
        for i, who in enumerate(spaces[start:] + spaces[:start]):
            version = _work(db, who, time.time())
            # Reconcile pre-upgrade and interrupted batches once per service
            # start, without invalidating existing projections or resending inputs.
            if not version and brain_loop.enabled(db, who) and who not in getattr(queue, "_brain_seen", set()):
                version = policy.generation(db, who), storage.epoch(db, who)
            if version:
                queue._curator_pos = start + i + 1
                return who, *version


def _events(db, who, generation):
    return [dict(row) for row in db.execute("""
        SELECT e.* FROM catalog_entries c JOIN memory_events e
          ON e.project=c.project AND e.owner=c.owner AND e.id=c.event
         AND e.note=c.note AND e.revision=c.revision
        WHERE c.project=? AND c.owner=? AND c.generation=?
          AND NOT EXISTS(SELECT 1 FROM catalog_exclusions x WHERE x.project=c.project
                         AND x.owner=c.owner AND x.note=c.note AND x.revision=c.revision)
        ORDER BY e.seq DESC""", (*who, generation))]


def _organize(queue, who, generation, epoch):
    """Yield between bounded batches. No transaction or file guard crosses a yield."""
    store = queue.store
    with store.db() as db, local_scan():
        db.execute("BEGIN")
        if not _valid(db, who, generation, epoch):
            return
        tag = local_context_tag("curator")
        events = _events(db, who, generation)
        hints = managed_evidence.weights(db, who)
    cards = {}
    for start in range(0, len(events), _BATCH):
        with store.db() as db, local_scan():
            db.execute("BEGIN")
            if not _valid(db, who, generation, epoch) or local_context_tag("curator") != tag:
                return
            for event in events[start:start + _BATCH]:
                card = source.load(db, who, event, hints)
                if card:
                    cards[card["id"]] = card
        yield
    with store.db() as db:
        db.execute("BEGIN")
        if not _valid(db, who, generation, epoch):
            return
        index = search.build(db, store, who, cards) if cards else None
    anchors = graph.anchors(cards)
    rows, proposals = [], {}
    for i, card in enumerate(cards.values()):
        if i and i % _BATCH == 0:
            yield
        with local_scan():
            if tag != local_context_tag("curator"):
                return
            steps, themes, project, peers = plan(index, card, anchors)
        supports = [_ref(cards[uid]) for uid in project["supports"]] if project else []
        # Keep the local graph independent of cloud availability. The model may
        # investigate one new pair, never choose a destination or publish a link.
        candidates = [p for p in peers if not p["metadata"]]
        data = dict(metadata=card["metadata"], steps=steps, themes=themes, project=project, supports=supports, model="skip")
        if candidates and not card["metadata"] and (not _linked(project) or card["kind"] == "decision"):
            peer = candidates[0]
            pair = tuple(sorted((card["id"], peer["id"])))
            proposals.setdefault(pair, []).append(data)
        rows.append(dict(note=card["id"], revision=card["revision"], event=card["event"]["id"], plan=data))

    # Probe eligible pairs before publishing. Only the normal managed queue
    # performs I/O. A new task dirties its inputs and causes a fresh pass.
    by_id = {r["note"]: r["plan"] for r in rows}
    # A recurring workspace or alias may bridge records that weren't
    # nearest neighbours. Investigate one unresolved pair only when no
    # semantic probe was already chosen for this card.
    offered = {uid for pair in proposals for uid in pair}
    with local_scan():
        for uid, clue in curator_discovery.discover(cards, by_id).items():
            if (uid in offered or cards[uid]["metadata"] or _linked(clue)
                    or _linked(by_id[uid]["project"])):
                continue
            peer = next((ref for ref in clue["supports"] if ref not in offered and
                         ref != uid and not cards[ref]["metadata"]), None)
            if peer:
                pair = tuple(sorted((uid, peer)))
                proposals[pair] = [by_id[uid]]
                offered.update(pair)
    pairs = list(proposals)
    for i in range(0, len(pairs), 4):
        queued = False
        with store.db(True) as db, local_scan():
            # Each pair has its own live source and grant checks inside consult.
            # A previous pair may have queued work, changing the space epoch.
            # Keep examining independent inputs, but require the ORIGINAL
            # epoch again at publication. Never write an out-of-date plan.
            if (not auto_catalog.enabled(db, who) or policy.generation(db, who) != generation
                    or tag != local_context_tag("curator")):
                return
            for key in pairs[i:i+4]:
                a, b = key
                state = curator_models.consult(db, who, queue, cards[a], cards[b],
                                               schedule=not brain_loop.enabled(db, who))
                if state == "skip":
                    continue
                queued |= state == "queued"
                for item in proposals[key]:
                    item["model"] = state
                    item["steps"].append("compare")
                    if state in ("pending", "conflict"):
                        item["steps"].append("review")
                    if state in ("declined", "conflict"):
                        item.update(project=None, supports=[])
                    if state in ("accepted", "pending"):
                        peer = cards[b] if item is by_id[a] else cards[a]
                        if state == "accepted" and not item["project"] and peer["explicit"] and peer["topic"]:
                            item["project"] = dict(name=peer["topic"], state="candidate",
                                supports=[peer["id"]], reason="本人已确认记录相关，项目归属仍需核对")
                            item["steps"].append("follow")
                        if _ref(peer) not in item["supports"]:
                            item["supports"].append(_ref(peer))
        if queued:
            queue.wake[True].set()
        yield
    with local_scan():
        if tag != local_context_tag("curator"):
            return
        _enrich(cards, by_id)
    for row in rows:
        data = row["plan"]
        project = data["project"]
        if "hold" not in data["steps"]:
            data["steps"].append("link" if _linked(project) else "candidate" if project else "keep")
        row["plan"] = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    with store.db(True) as db, local_scan():
        if not _valid(db, who, generation, epoch) or tag != local_context_tag("curator"):
            return
        if storage.publish(db, who, generation, epoch, rows):
            db.execute("INSERT OR REPLACE INTO curator_runs VALUES(?,?,?,?,?,?)",
                       (*who, generation, epoch, int(time.time()), len(events)))
        else:
            return
    queue._astra_check = 0
    yield
    expanded = yield from history_index.scan(queue, who, generation, epoch, cards)
    if expanded is None:
        return
    brain_loop.seed(queue, who, generation, epoch, expanded)
    queue._brain_seen = getattr(queue, "_brain_seen", set()) | {who}


def tick(queue):
    if queue.stop.is_set():
        return False
    job = getattr(queue, "_curator_job", None)
    if job is None:
        selected = _choose(queue)
        if not selected:
            return False
        job = _organize(queue, *selected)
    queue._curator_job = None
    if next(job, False) is False:
        return False
    queue._curator_job = job
    return True


def overview(db, who, queue=None):
    out = dict(enabled=auto_catalog.enabled(db, who), processed=0, linked=0, candidates=0,
               themed=0, updated=0, waiting=0, projects=0, filed=0, directories=0, organized=0)
    if not out["enabled"]:
        return out
    generation = policy.generation(db, who)
    active = brain_loop.enabled(db, who)
    out["brain"] = dict(enabled=active)
    if active:
        out["brain"].update(brain_loop.brain_store.overview(db, who, generation))
    row = db.execute("""SELECT * FROM curator_runs WHERE project=? AND owner=?
        AND generation=? AND epoch=?""", (*who, generation, storage.epoch(db, who))).fetchone()
    if not row:
        out["waiting"] = db.execute("""SELECT count(*) FROM notes n WHERE n.project=? AND n.owner=?
            AND n.status='active' AND n.scope='private' AND NOT EXISTS (
                SELECT 1 FROM catalog_exclusions x WHERE x.note=n.id AND x.revision=n.revision
                AND x.project=n.project AND x.owner=n.owner)""", who).fetchone()[0]
        return out
    out.update(processed=row["scanned"], updated=row["updated"])
    out.update(dict(db.execute("""SELECT
        count(*) FILTER (WHERE json_extract(plan,'$.project.state')='linked') linked,
        count(*) FILTER (WHERE json_extract(plan,'$.project.state')='candidate') candidates,
        count(*) FILTER (WHERE json_array_length(plan,'$.themes')>0) themed,
        count(DISTINCT CASE WHEN json_extract(plan,'$.project.state')='linked'
                       THEN json_extract(plan,'$.project.name') END) projects,
        count(*) FILTER (WHERE json_array_length(plan,'$.paths')>0) filed,
        count(*) AS organized
        FROM curator_plans WHERE project=? AND owner=? AND generation=?""",
        (*who, generation)).fetchone()))
    paths = {r[0]: {"paths":json.loads(r[1])} for r in db.execute(
        "SELECT note,json_extract(plan,'$.paths') FROM curator_plans WHERE project=? AND owner=? "
        "AND generation=? AND json_array_length(plan,'$.paths')>0", (*who, generation))}
    if active:
        routes = history_index.channels(db, who, generation)
        if routes:
            out["history"] = history_index.history_coverage.summary(db, who, generation, routes)
    if out["organized"] or out.get("history", {}).get("eligible") or (active and queue):
        details = {}
        with local_scan():
            _, current = _resolve(db, who, queue, details=details)
        if "horizon" in details:
            out["horizon"] = details["horizon"]
        if "knowledge" in details:
            out["knowledge"] = details["knowledge"]
        if current:
            out["organized"] = len(current)
            paths = current
            links = [p["project"]["name"] for p in current.values() if _linked(p.get("project"))]
            out["linked"], out["projects"] = len(links), len(set(links))
            out["brain"]["filed"] = sum(plan.get("brain", {}).get("action") == "file"
                                          for plan in current.values())
            out["candidates"] = sum((plan.get("project") or {}).get("state") == "candidate"
                                     for plan in current.values())
            out["filed"] = sum(bool(plan["paths"]) for plan in current.values())
            out["themed"] = sum(bool(plan["themes"]) for plan in current.values())
        else:
            out["brain"]["filed"] = 0
    out["directories"] = len(storage.directories(paths))
    return out


def materialized(db, who, queue=None, *, details=None):
    """Revalidate the current projection in one snapshot. Never serve stale support."""
    if not auto_catalog.enabled(db, who) or not db.execute("""
        SELECT 1 FROM curator_runs WHERE project=? AND owner=? AND generation=? AND epoch=?""",
        (*who, policy.generation(db, who), storage.epoch(db, who))).fetchone():
        return {}, {}
    with local_scan():
        return _resolve(db, who, queue, details=details)


def prepare_studio(db, who, queue, result):
    """Keep only labels, dates and locators. No source bodies, titles or records."""
    details = {}
    cards, plans = _resolve(db, who, queue, details=details, assembling=result)
    profiles = curator_dossiers.project_profiles(cards, plans)
    details["archives"] = profiles + details.get("archives", [])
    stubs = {}
    for uid, card in cards.items():
        event = {k: card["event"][k] for k in (
            "project", "owner", "note", "revision", "status", "scope", "occurred", "received", "seq"
        ) if k in card["event"]}
        stubs[uid] = dict(id=uid, revision=card["revision"], kind=card["kind"], branch=card["branch"],
                          metadata=True, event=event, history=card.get("history"), analysis=card.get("analysis"))
    return stubs, plans, details


def _resolve(db, who, queue=None, *, details=None, assembling=None):
    if details is not None and assembling is None:
        prepared = astra_knowledge.studio(db, who, queue, details)
        if prepared is not None:
            return prepared
    rows = db.execute("""SELECT p.plan,e.* FROM curator_plans p
        JOIN memory_events e ON e.id=p.event AND e.project=p.project AND e.owner=p.owner
            AND e.note=p.note AND e.revision=p.revision
        WHERE p.project=? AND p.owner=? AND p.generation=? ORDER BY e.seq DESC""",
        (*who, policy.generation(db, who))).fetchall()
    cards, plans = {}, {}
    hints = managed_evidence.weights(db, who)
    for row in rows:
        event = dict(row)
        plan_data = json.loads(event.pop("plan"))
        card = source.load(db, who, event, hints)
        if card and card["metadata"] == plan_data["metadata"]:
            if details is not None and assembling is None:
                astra_knowledge.learning_proof(db, who, card)
            cards[card["id"]] = card
            plans[card["id"]] = plan_data
    # Re-evaluate only local derivations; this path never schedules a model.
    saved = {}
    for uid, card in cards.items():
        data = plans[uid]
        if any(r["id"] not in cards or cards[r["id"]]["revision"] != r["revision"]
               for r in data["supports"]):
            return {}, {}
        saved[uid] = data["project"], data["paths"]
        if "prior" in data:
            data["project"] = data.pop("prior")
        data["steps"] = [s for s in data["steps"] if s not in ("cluster", "file", "candidate", "link", "keep")]
        p = data["project"]
        if p:
            if any(key not in cards for key in p["supports"]):
                return {}, {}
            fresh = _consider(card, [cards[key] for key in p["supports"]])
            reviewed = (data["model"] == "accepted" and p["state"] == "candidate"
                        and any(cards[key]["explicit"] and cards[key]["topic"] == p["name"]
                                for key in p["supports"]))
            if not reviewed and (not fresh or fresh["name"] != p["name"] or (_linked(p) and not _linked(fresh))):
                return {}, {}
    _enrich(cards, plans)
    for uid, data in plans.items():
        prior, paths = saved[uid]
        if "hold" not in data["steps"]:
            data["steps"].append("link" if _linked(prior) else "candidate" if prior else "keep")
        if prior != data["project"] or paths != data["paths"]:
            return {}, {}
    if details is not None and brain_loop.enabled(db, who):
        history_index.overlay(db, who, queue, cards, plans, hints)
    batches = {}
    brain_loop.project(db, who, cards, plans, queue, batches=batches)
    if details is not None:
        details.update(horizon_loop.view(db, who, queue, cards, plans, batches))
        if assembling is not None:
            astra_knowledge.overlay(db, who, cards, plans, assembling, details)
        elif any(c.get("learning") for c in cards.values()):
            # A new, local-only space can have a user-confirmed fact history
            # without ever importing a document or enabling either provider.
            import astra_evolution
            learned = {k:c for k,c in cards.items() if c.get("learning")}
            details["evolution"] = astra_evolution.build(learned, plans)
    return cards, plans


def _current(db, who, projection=None):
    cards, plans = projection if projection is not None else materialized(db, who)
    for uid in sorted(cards, key=lambda k: (cards[k]["event"]["occurred"], cards[k]["event"]["seq"]), reverse=True):
        card, data = cards[uid], plans[uid]
        p = data["project"]
        project = (dict(name=p["name"], state=p["state"], reason=p["reason"], auto=bool(p.get("auto")),
                        basis=p.get("basis"))
                   if p else None)
        yield card, dict(**_ref(card), project=project, themes=data["themes"], paths=data["paths"],
                         analysis=card.get("analysis"),
                         brain=data.get("brain"), history=card.get("history"),
                         supports=data["supports"], model=MODELS[data["model"]],
                         steps=[LABELS[s] for s in data["steps"]])


def page(db, who, cmd, queue=None):
    details = dict(categories=[], agenda=[])
    cards, plans = materialized(db, who, queue, details=details)
    profiles = {(p["name"],p["branch"]): p for p in curator_dossiers.project_profiles(cards, plans)}
    for p in details.pop("archives", []):
        profiles[p["name"], p["branch"]] = p
    out = dict(**details, offset=cmd.offset, items=[], groups=[], more=False,
               directories=storage.directories(plans), profiles=list(profiles.values()))
    groups = defaultdict(list)
    items = []
    path = getattr(cmd, "path", [])
    query = getattr(cmd, "query", "").strip().casefold()
    branch = getattr(cmd, "branch", None)
    for card, item in _current(db, who, (cards, plans)):
        keys = [("theme", name) for name in item["themes"]]
        p = item["project"]
        if p:
            keys.append((p["state"], p["name"]))
        for key in keys:
            groups[key].append(card)
        if cmd.group and (cmd.state, cmd.group) not in keys:
            continue
        if branch is not None and card["branch"] != branch:
            continue
        if query:
            tags = item.get("analysis") or {}
            values = [name for _, name in keys] + [part for route in item["paths"] for part in route]
            if not any(query in name.casefold() for name in [*values, tags.get("subject", "")]):
                continue
        if path and not any(route[:len(path)] == path for route in item["paths"]):
            continue
        items.append(item)
    for (state, name), members in groups.items():
        # Never infer a project timeline that crosses development branches.
        selected = [n for n in members if n["branch"] == members[0]["branch"]]
        by_id = {n["id"]: n for n in selected}
        timeline = [_ref(by_id[key]) for key in graph.chronology(selected)]
        if timeline:
            out["groups"].append(dict(state=state, name=name, count=len(members), timeline=timeline))
    out["groups"].sort(key=lambda g: (g["state"] == "theme", -g["count"], g["name"]))
    end = cmd.offset + cmd.limit
    out.update(items=items[cmd.offset:end], total=len(items), more=len(items) > end)
    return out
