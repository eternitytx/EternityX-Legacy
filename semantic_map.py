"""Local proposals over the current private, revision-checked directory.

Only bounded labels, scores and revision pointers leave compilation. Vectors
choose things to investigate. They cannot create a relation or move a note.
"""
from collections import defaultdict
from hashlib import sha256
import json

import numpy as np

import agent_tools
import curator_graph
from ranking import normalize


def neighbors(vectors, cards, *, k=12):
    """Reuse indexed passage embeddings. Small blocks avoid an N² resident matrix."""
    groups = defaultdict(list)
    for uid, c in cards.items():
        if uid in vectors and curator_graph._valid(c) and not c.get("metadata"):
            groups[curator_graph._scope(c)].append(uid)
    result = {}
    for keys in groups.values():
        if len(keys) < 2:
            continue
        keys.sort()
        # The second vector pools passage chunks. A shared project name in
        # two titles must not by itself make two tasks seem equivalent.
        matrix = np.stack([vectors[uid][1] for uid in keys])
        for start in range(0, len(keys), 48):
            scores = matrix[start:start+48] @ matrix.T
            for key, row in zip(keys[start:start+48], scores):
                chosen = np.argsort(-row, kind="stable")[:k+1]
                result[key] = {keys[i]: round(min(1.0, float(row[i])), 5)
                               for i in chosen if keys[i] != key and np.isfinite(row[i]) and row[i] > 0}
    return result


def _name(plan):
    p = plan.get("project") or {}
    return p.get("name", "") if p.get("state") == "linked" else ""


def _available(card, plan):
    a = card.get("astra") or {}
    p = plan.get("project") or {}
    if (not curator_graph._valid(card) or not all(curator_graph._scope(card)[:2])
            or any(x.get(k) for x in (card, plan, p) for k in ("locked","metadata","excluded","rejected"))
            or card.get("decision") == "reject" or plan.get("model") in (
                "declined", "rejected", "pending", "queued", "undone", "conflict")
            or set(plan.get("steps", ())) & {"reject","hold","locked","review"}
            or a.get("local_only") or a.get("labels_only") or a.get("masked")
            or a.get("isolated") or a.get("project_route") or a.get("reconciled")
            or a.get("review") not in ("", None, "reissue")
            or a.get("role") == "待核实" or a.get("period") in ("已废弃","需复核")
            or a.get("lifecycle") in ("expired","core")):
        return False
    if a:
        return bool(card["event"]["source"] == "historical" and a.get("evidence")
                    and a.get("quote") and a.get("branch_verified", True))
    return bool(card["event"]["source"] == "learning" and card.get("learning", {}).get("origin") == "user")


def _id(parts):
    return sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _ref(card, plan):
    tag = card.get("astra") or {}
    ref = dict(id=card["id"], revision=card["revision"], project=_name(plan), evidence=tag.get("evidence", 1),
               source_date=tag.get("source_date", ""), subject=tag.get("subject", ""))
    if tag.get("span"):
        ref["span"] = tag["span"]
    return ref


def _origin(card):
    event = card["event"]
    return (card.get("astra") or {}).get("origin_id") or event.get("source_event") or event["id"]


def _same(a, b):
    import project_identity
    return (_origin(a) == _origin(b) or bool(project_identity.source_keys(a) & project_identity.source_keys(b))
            or normalize(a["body"]) == normalize(b["body"]))


def _ready(card):
    # A planning hint only. Dispatch reconstructs the actual authorisation.
    return not card.get("astra") or card["astra"].get("plannable", False)


def _named_leads(pool, plans, known):
    """A named but inconclusive body of work can be offered for review.

    A preference can describe the work being considered. It is never an
    anchor for a project, or a reason to enrol another note automatically.
    Use only actual, independent occurrences in the quoted passages.
    """
    import agent_routing
    import astra_projects as projects
    import project_identity
    groups = defaultdict(list)
    for uid, card in pool.items():
        p = plans[uid].get("project") or {}
        if p.get("state") not in ("linked","candidate") or not p.get("name"):
            continue
        row = projects._entry(card, plans[uid])
        if (not row or not row["in_quote"] or row["kind"] not in ("name","workflow","flow")
                or row["domain"] in ("其他","个人习惯","产品与设备")
                or not row["proof"] or not (row["parts"] or row["labels"] or row["procedural"])
                or not row["allowed"] and row["role"] != "偏好"):
            continue
        groups[curator_graph._scope(card),p["name"],row["domain"]].append(row)
    for ((_,_,branch),name,_), rows in groups.items():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda r:r["uid"])
        records = [pool[r["uid"]] for r in rows]
        blocked = agent_routing._conflicts(records, {"findings":[]})
        copies = project_identity.source_groups({c["id"]:project_identity.source_keys(c) for c in records})
        rows = [r for i,r in enumerate(rows,1) if i not in blocked]
        established = (name,branch) in known
        def linked(r):
            return r["prior"].get("state") == "linked"
        anchors = [r for r in rows if r["allowed"] and linked(r) == established]
        for row in rows:
            if linked(row):
                continue
            for anchor in anchors:
                if (copies[row["uid"]] == copies[anchor["uid"]]
                        or row["proof"] in anchor["proof"] or anchor["proof"] in row["proof"]
                        or not (anchor["directive"] or anchor["procedural"]
                                or anchor["labels"] & {"目标","决策","测试","进展","交接"})):
                    continue
                if not established and not (row["kind"] == anchor["kind"] == "name"
                        and (row["parts"] | row["labels"]) != (anchor["parts"] | anchor["labels"])):
                    continue
                yield row["uid"], anchor["uid"], name, ("member" if established else "cluster"), sorted(
                    row["labels"] | row["parts"] | anchor["labels"] | anchor["parts"])
                break


def _open_facts(cards, plans, closest, seen):
    """Synonyms are allowed into the comparison queue, never a fact chain.

    Select mutual, nontrivial passage neighbours with independent provenance.
    A named project, audience, branch or a concrete subject disagreement is
    a hard boundary. The model may abstain. Document dates don't order facts.
    """
    def group(uid, c):
        tag = c.get("astra", {})
        if (not tag or tag["role"] not in ("事实", "纠正", "偏好", "规则", "决策")
                or (plans[uid].get("project") or {}).get("state") == "candidate"):
            return
        name = _name(plans[uid]) or tag.get("project_hint")
        return (curator_graph._scope(c), name or "", tag["domain"], tag["applies"])

    groups = {uid: group(uid, c) for uid, c in cards.items()}
    features = {uid: agent_tools._signals(c["body"]) for uid,c in cards.items() if groups[uid]}
    best = {}
    for uid, g in groups.items():
        if not g:
            continue
        a = cards[uid]
        for other, cosine in closest.get(uid, {}).items():
            if cosine < .70 or groups.get(other) != g:
                continue
            b = cards[other]
            common = features[uid] & features[other]
            if g[1]:
                common -= agent_tools._signals(g[1] + "项目")
            x, y = a["astra"].get("subject"), b["astra"].get("subject")
            if x and y and normalize(x) != normalize(y) and x not in b["body"] and y not in a["body"]:
                continue
            if _same(a, b) or not agent_tools._supported(common):
                continue
            if not (x and x == y) and len(common) < 3 and cosine < .84:
                continue
            score = cosine + .1 * bool(x and x == y) + min(len(common), 10) * .01
            best[uid] = max(best.get(uid, (0, "")), (score, other))
    for uid, (_, other) in best.items():
        if uid < other and best.get(other, (0, None))[1] == uid and frozenset((uid, other)) not in seen:
            if cards[uid]["astra"]["role"] == "纠正" and cards[other]["astra"]["role"] != "纠正":
                yield other, uid
            else:
                yield uid, other


FACT_CHOICES = ("supplement","reaffirm","different","corrects","withdraws")
CROSS_CHOICES = ("method","deliverable","workflow","standard","depends_on")


def _scoped_links(pool, plans, profiles, original, vectors):
    """Re-establish each name using only sources eligible on both sides.

    The initial local project may have selected a witness that cannot participate
    in a wider comparison. Do not just drop that reference. Require an independent
    proof of the same name for the exact revision in this narrower pool.
    """
    import astra_connections
    import astra_projects
    import curator_dossiers
    scoped = {k:c for k,c in pool.items() if astra_connections._safe(k,c,plans[k])}
    if len({_name(plans[k]) for k in scoped}) < 2:
        return [], []
    base = {k:dict(plans[k], project=original[k]) for k in scoped}
    for k, p in astra_projects.discover(scoped,base).items():
        if p["state"] == "linked" and p["name"] == _name(plans[k]):
            base[k]["project"] = p
    known = {(p["name"],p["branch"]) for p in profiles}
    narrower = [p for p in curator_dossiers.project_profiles(scoped,base)
                if (p["name"],p["branch"]) in known]
    return astra_connections.assess(scoped,base,narrower,neighbors=neighbors(vectors,scoped))


def propose(cards, plans, profiles, alternatives, vectors, reviews, *, discovery, original):
    """Offers are disposable and not routed back into another model as evidence."""
    import astra_evolution

    pool = {uid:c for uid,c in cards.items() if _available(c, plans[uid])}
    closest = neighbors(vectors, pool)
    ready = {k:c for k,c in pool.items() if _ready(c)}
    seen = {frozenset(r["id"] for r in review["refs"]) for review in reviews}
    proposals = {}

    def add(lane, left, right, choices, *, local="", clues=(), topic="", attribute="", subject="", directed=False):
        if left not in pool or right not in pool or left == right:
            return
        a, b = pool[left], pool[right]
        if (_same(a, b) or curator_graph._scope(a) != curator_graph._scope(b)
                or not choices or local and local not in choices):
            return
        if lane == "fact" and _name(plans[left]) != _name(plans[right]):
            return
        pair = frozenset((left, right))
        eligible = all(k in ready for k in pair)
        if pair in seen or not (eligible or local):
            return
        refs = [_ref(c, plans[c["id"]]) for c in (a,b)]
        # An id covers both original passages and their interpretation, never
        # a score or a display label. Rebuilding the same view is idempotent.
        sig = _id(["semantic-v1",lane,curator_graph._scope(a),topic,attribute,subject,
                   sorted(choices),directed,[(r["id"],r["revision"],r["project"],c["event"]["id"],
                                            r["evidence"],_id(c["body"])) for r,c in zip(refs,(a,b))]])
        score = closest.get(left, {}).get(right, closest.get(right, {}).get(left))
        proposals[sig] = dict(lane=lane, choices=list(choices), local=local, clues=list(clues)[:4],
                              topic=topic, attribute=attribute, subject=subject, branch=a["branch"],
                              directed=directed, refs=refs, similarity=score, plannable=eligible)
        seen.add(pair)

    if discovery and profiles:
        links, pending = _scoped_links(pool, plans, profiles, original, vectors)
        for link in links:
            kind = link["kind"]
            if kind in CROSS_CHOICES:
                add("cross", link["source"]["id"], link["target"]["id"], [kind],
                    local=kind, clues=link.get("clues", ()), directed=kind == "depends_on")
        for pair in pending:
            kinds = [k for k in pair["kinds"] if k in CROSS_CHOICES[:-1]]
            add("cross", pair["source"]["id"], pair["target"]["id"], kinds)
        # All competing projects must have a concrete, named witness. Do not
        # silently choose one when its competitor has vanished from scope.
        known = {(p["name"], p["branch"]) for p in profiles}
        for uid, options in alternatives.items():
            if uid not in pool or _name(plans[uid]):
                continue
            for option in options:
                name = option["name"]
                if (name, pool[uid]["branch"]) not in known:
                    continue
                witnesses = [k for k in option["supports"] if k in pool and _name(plans[k]) == name]
                if witnesses:
                    add("project", uid, sorted(witnesses)[0], ["member"], topic=name,
                        local="member", clues=option.get("basis", {}).get("signals", ()))
    if discovery:
        for uid, anchor, name, relation, clues in _named_leads(
                pool, plans, {(p["name"],p["branch"]) for p in profiles}):
            if uid not in alternatives:
                add("project",uid,anchor,[relation],topic=name,local=relation,clues=clues)
    for item in astra_evolution.fact_candidates(pool, plans, reviews=reviews):
        a,b = item["refs"]
        add("fact", a["id"], b["id"], FACT_CHOICES, topic=item.get("project",""),
            attribute=item.get("attribute",""), subject=item.get("subject",""))
    for a,b in _open_facts(ready, plans, neighbors(vectors, ready), seen):
        add("fact", a, b, FACT_CHOICES, topic=_name(plans[a]))
    return proposals
