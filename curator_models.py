"""A bounded pair consultation inside the planner's write transaction and local_scan."""
import json

import agent_routing
import agent_tools as tools
import automation_policy as policy
import catalog_source
import evolution
import managed_evidence as evidence
import managed_learning as managed
import memory_events
import project_evidence


def _prior(db, who, queue, pair, hints):
    """A revision pair is unordered even across generations, goals and providers."""
    a, b = map(tools.ref, pair)
    rows = db.execute("""SELECT t.* FROM managed_refs a JOIN managed_refs b ON b.job=a.job
        JOIN managed_tasks t ON t.job=a.job
        WHERE a.note=? AND a.revision=? AND b.note=? AND b.revision=?
          AND t.project=? AND t.owner=?""", (*a, *b, *who)).fetchall()
    states = set()
    for row in rows:
        state = row["state"]
        if state not in ("accepted", "pending", "queued", "running"):
            continue
        if row["provider"] != "local" and queue is None:
            continue
        try:
            notes, spans, _ = managed._inputs(db, who, queue, row, hints=hints)
        except tools.Obsolete:
            continue
        if len(notes) != 2 or not evidence.whole(notes, spans):
            continue
        if state in ("queued", "running"):
            states.add("queued")
        elif row["route"] == "duplicate":
            continue
        elif row["route"] == "conflict":
            states.add("conflict")
        elif state == "pending":
            states.add("pending")
        elif row["reason"] in ("owner_review","astra_review"):
            effect = evolution._reviewed_effect(row, notes, spans)
            if effect and effect["effect"] == "relation":
                states.add("accepted")
    for state in ("conflict", "accepted", "pending", "queued"):
        if state in states:
            return state
    # Never revive a stale, empty, failed or indeterminate attempt. In
    # particular _put can normally revive an unsent stale job.
    if rows:
        return "skip"
    if project_evidence.has_table(db, "agent_jobs") and db.execute(
            """SELECT 1 FROM agent_jobs WHERE project=? AND owner=? AND mode IN ('flash','astra','progressive')
               AND json(refs) IN (json(?),json(?)) LIMIT 1""",
            (*who, json.dumps([a, b]), json.dumps([b, a]))).fetchone():
        return "skip"
    return None


def _route(pair):
    a, b = pair
    if tools.comparable(a["body"]) == tools.comparable(b["body"]):
        return None
    rule = evidence.pair_rule(pair, "")
    if rule == "duplicate":
        return None
    shared = set.intersection(*(tools._signals(n["title"] + " " + n["body"]) for n in pair))
    for n in pair:
        shared -= tools._signals(n["topic"] + "项目") if n["topic"] else set()
    if rule != "conflict" and not (managed._literal_pair(pair) or tools._supported(shared)):
        return None
    if rule == "conflict" or agent_routing._conflicts(pair, {"findings": []}) == {1, 2}:
        return evidence.route(pair, "conflict")
    decisions = [n for n in pair if n["kind"] == "decision"]
    stages = {(n["record"] or {}).get("stage") for n in pair}
    if decisions and (len(decisions) == 2 or decisions[0]["revision"] > 1 or len(stages) > 1):
        return evidence.route(pair, "related")
    return "flash", "relations", "neighbor"


def consult(db, who, queue, left, right, *, schedule=True):
    """Only 'queued' means the caller should wake the normal managed worker."""
    version = policy.generation(db, who)
    if (not managed._active(db, who, version) or left["id"] == right["id"]
            or any(c["metadata"] or not c["body"].strip() for c in (left, right))):
        return "skip"
    hints = evidence.weights(db, who)
    pair = []
    for card in (left, right):
        uid, rev = tools.ref(card)
        event = memory_events.lookup(db, who, uid, rev)
        if (not event or any(card["event"].get(k) != v for k, v in event.items())
                or card["event"].get("generation", version) != version):
            return "skip"
        if project_evidence.has_table(db, "catalog_exclusions") and db.execute(
                "SELECT 1 FROM catalog_exclusions WHERE project=? AND owner=? AND note=? AND revision=?",
                (*who, uid, rev)).fetchone():
            return "skip"
        try:
            note = evidence.source(db, who, event, hints)
        except tools.Obsolete:
            return "skip"
        if (any(note[k] != card[k] for k in ("title", "body", "kind", "record"))
                or evidence.branch(note) != card["branch"] or len(note["project_keys"]) > 1
                or not evidence.cloud_safe(note) or evidence.has_brief(db, who, note)):
            return "skip"
        pair.append(note)
    if (not evolution.reviewable(db, who, pair)
            or tools.group(pair[0]["record"]) != tools.group(pair[1]["record"])):
        return "skip"
    pair.sort(key=lambda n: (n["event"]["occurred"], n["id"]))
    # A veto is terminal even though catalog_source also suppresses these notes.
    if managed._declined(db, who, pair):
        return "declined"
    for n in pair:
        if n["event"]["source"] == "writer":
            if not evidence.learning_binding(db, who, n):
                return "skip"
        elif not catalog_source.eligible(db, who, n["event"]):
            return "skip"
    previous = _prior(db, who, queue, pair, hints)
    if previous:
        return previous
    if not schedule:
        return "skip"
    pages = evidence.pages(pair)
    if len(pages) != 1 or not evidence.whole(pair, pages[0]):
        return "skip"
    route = _route(pair)
    if not route:
        return "skip"
    if queue is None or policy.mode(db, who) != "managed":
        return "unavailable"
    provider, task, _ = route
    message = managed._message(db, who, queue, provider, task, pair, pages[0])
    if not message:
        return "unavailable"
    event = dict(pair[-1]["event"], generation=version, trigger="curator")
    if managed._put(db, who, event, pair, pages[0], route, binding=message["fingerprint"]):
        return "queued"
    return "skip"
