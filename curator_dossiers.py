"""Transient, owner-local project profiles. Only revision pointers leave the projection."""
from collections import defaultdict
from datetime import date

import astra_projects
import curator_graph as graph
import project_activity as activity
import project_evidence as evidence
import project_links
import project_identity
from ranking import normalize


_FIELDS = ("目标与范围", "架构与环境", "决策与原因", "实现进度", "工作进展", "测试通过", "上线已确认",
           "上线记录", "验收已确认", "验收记录", "变更记录", "遗留问题", "待办", "交接", "别名依据", "最近变化")
_HISTORY = ("目标", "范围", "架构", "决策", "规则", "进展", "测试", "上线", "验收", "变更", "问题", "待办", "交接",
            *astra_projects._WORK, "别名", "子流程", "工作")
_STAGES = {"decided": "决策与原因", "implemented": "实现进度", "tested": "测试通过",
           "released": "上线记录", "accepted": "验收记录"}


def _ref(card):
    return dict(id=card["id"], revision=card["revision"])


def _history(card):
    return bool(card.get("astra") or card.get("history") or card["event"].get("source") == "historical")


def _time(card):
    if _history(card):
        # Sort by source document date only. Neither the migration nor its
        # receipt timestamp is the date on which a claim became true.
        day = astra_projects.source_date(card)
        stamp = (date.fromisoformat(day) - date(1970, 1, 1)).days * 86400 if day else 0
        return stamp, 0, card["id"]
    return graph._time(card), card["event"].get("seq", 0), card["id"]


def _eligible(card, plan):
    if "astra" in card:
        quote = astra_projects.paragraph(card)
        if not quote or evidence.branch_of(dict(title=card["title"], body=quote)) not in ("", card["branch"]):
            return False
    return (not card["metadata"] and not plan.get("metadata") and graph._valid(card)
            and card["event"].get("source") not in ("model", "assistant")
            and plan.get("decision") != "reject"
            and (plan.get("brain") or {}).get("action") not in ("review", "hold", "reject")
            and (plan.get("project") or {}).get("state") not in ("reject", "rejected", "excluded")
            and not any(r.get(k) for r in (card, plan, plan.get("project") or {}) for k in astra_projects._BLOCK)
            and card["bucket"] != "review"
            and plan.get("model") not in ("declined", "conflict", "pending", "queued", "rejected")
            and not set(plan.get("steps", ())) & {"hold", "review", "reject", "locked"})


def _linked(card, plan, cards, plans):
    project = plan.get("project")
    if not project or project["state"] != "linked" or not _eligible(card, plan):
        return False
    name = project["name"]
    record = card.get("record") or {}
    if (not name or record.get("topic", name) != name or record.get("branch", card["branch"]) != card["branch"]
            or (card["explicit"] and card["topic"] and normalize(card["topic"]) != normalize(name))):
        return False
    refs = {r["id"]: r["revision"] for r in plan.get("supports", ())}
    # Historical links are rebuilt separately from the ordinary plan. Check
    # both sets of revision bindings before exposing even a derived label.
    if basis := project.get("basis"):
        expected = {card["id"], *project.get("supports", ())}
        stamps = {ref["id"]: ref["revision"] for ref in basis.get("refs", ())}
        if (set(stamps) != expected or basis.get("kind") not in ("phase", "workflow", "alias", "subflow")
                or any(k not in cards or cards[k]["revision"] != rev for k, rev in stamps.items())):
            return False
    for key in project.get("supports", ()):
        peer = cards.get(key)
        if (not peer or key != peer["id"] or key == card["id"] or graph._scope(peer) != graph._scope(card)
                or not _eligible(peer, plans.get(key, {})) or refs.get(key, peer["revision"]) != peer["revision"]):
            return False
    return True


def _stage(card):
    if _history(card):
        return "unknown"
    record = card.get("record") or {}
    stage = record.get("stage", "unknown")
    if stage == "proposed":
        return stage
    if stage in _STAGES:
        proof = record.get("evidence", "").strip()
        sources = card["body"] + "\n" + proof
        if not proof or evidence._milestone_denied(stage, card["title"] + "\n" + sources, sources):
            return "unknown"
        return stage
    # A link alone never establishes a release or acceptance.
    return evidence.direct(dict(card, strength=3, decision="")) or "unknown"


def _confirmed(card, stage):
    record = card.get("record") or {}
    return (stage in _STAGES and record.get("stage") == stage
            and record.get("certainty") == "confirmed" and bool(record.get("evidence", "").strip()))


def _unique(rows):
    # Confirmed records come first in each field. Keep timeline sorting
    # independent of certainty. A historical copy cannot confirm a stage.
    def priority(pair):
        card, stage = pair
        return _confirmed(card, stage), not _history(card), bool(card.get("record")), _time(card)

    ordered = sorted(((c, _stage(c)) for c in rows), key=priority, reverse=True)
    keys = {}
    for card, stage in ordered:
        text = astra_projects.fingerprint(card["body"] or card["title"])
        keys[card["id"]] = project_identity.source_keys(card) | {(stage, "text", text)}
    sources = project_identity.source_groups(keys)
    selected = {}
    for card, stage in ordered:
        selected.setdefault(sources[card["id"]], (card, stage))
    return list(selected.values())


def _aliases(card, name):
    if _history(card) or not (card["explicit"] or card.get("record")):
        return []
    text = project_links._text(card)
    if project_links._EXCLUDE.search(text) or evidence._UNCERTAIN.search(text):
        return []
    _, declared = project_identity.declarations(text, name, implicit=True)
    return [alias for kind, alias in declared if kind == "alias" and normalize(alias) != normalize(name)]


def _origin(card, stage):
    if _history(card):
        return dict(**_ref(card), origin="history", paragraph=(card.get("astra") or {}).get("evidence", 0),
                    occurred=0, source_date=astra_projects.source_date(card))
    return dict(**_ref(card), origin="confirmed" if _confirmed(card, stage) else "source",
                paragraph=0, occurred=card["event"].get("occurred") or 0, source_date="")


def _profile(name, branch, rows, plans, owners):
    selected = _unique(rows)
    by_id = {card["id"]: card for card, _ in selected}
    fields, streams, aliases, records, basis = defaultdict(dict), defaultdict(list), {}, [], []
    provenance = [_origin(card, stage) for card, stage in selected]
    for card, stage in selected:
        uid = card["id"]
        link = plans[uid]["project"].get("basis")
        plain, declared = project_identity.declarations(card["body"], name, implicit=not _history(card))
        if link:
            # Never retain unvalidated reason strings or source prose.
            labels = set(link.get("signals", ())).intersection(_HISTORY)
            basis.append(dict(**_ref(card), kind=link["kind"], signals=sorted(labels),
                              refs=[dict(id=r["id"], revision=r["revision"]) for r in link["refs"]]))
        else:
            material = normalize(plain).replace(normalize(name), " ")
            labels = astra_projects.clues(material) | astra_projects.components(material)
        parts = labels.intersection(astra_projects._WORK)
        for label in parts:
            streams[label].append(_ref(card))
        if _history(card):
            # Do not use old material to open/close present tasks, declare
            # aliases, or advance any milestone. Labels carry no prose.
            labels.update("别名" if kind == "alias" else "子流程" for kind, _ in declared)
            for label in labels or {"工作"}:
                fields["历史" + label + "线索"][uid] = _ref(card)
            continue
        text = project_links._text(card)
        for alias in _aliases(card, name):
            key = normalize(alias)
            if owners[branch, key] == {name}:
                aliases.setdefault(key, alias)
                fields["别名依据"][uid] = _ref(card)
        for label, pattern in (("目标与范围", astra_projects._OBJECTIVE), ("目标与范围", astra_projects._SCOPE),
                               ("架构与环境", astra_projects._ARCH), ("交接", astra_projects._HANDOFF),
                               ("变更记录", astra_projects._CHANGE)):
            if pattern.search(text):
                fields[label][uid] = _ref(card)
        if stage in _STAGES:
            label = _STAGES[stage]
            if stage in ("released", "accepted") and _confirmed(card, stage):
                label = "上线已确认" if stage == "released" else "验收已确认"
            fields[label][uid] = _ref(card)
        elif (stage == "unknown" and card["kind"] == "decision" and evidence._DECIDED.search(card["body"])
              and not evidence.denied("decided", text) and not activity.mixed(text)):
            fields["决策与原因"][uid] = _ref(card)
        records.append((card, dict(card["event"], stage=stage, updated="",
                                  source=card["event"].get("source", ""), occurred=graph._time(card))))
    # Reuse the same scoped task-closure rules as the project handoff. Never
    # copy an excerpt, or reinterpret a generic progress item as a milestone.
    for uid, field, _ in activity.excerpts(records, name):
        if field in ("todos", "blockers"):
            fields["待办" if field == "todos" else "遗留问题"][uid] = _ref(by_id[uid])
        elif field == "progress" and not by_id[uid].get("record") and _stage(by_id[uid]) == "unknown":
            fields["工作进展"][uid] = _ref(by_id[uid])
    dated = sorted((c for c in by_id.values() if _time(c)[0] > 0), key=_time, reverse=True)
    recent = [_ref(c) for c in dated if not _history(c)][:5]
    fields["最近变化"] = {r["id"]: r for r in recent}
    labels = (*_FIELDS, *("历史" + label + "线索" for label in _HISTORY))
    return dict(name=name, branch=branch, count=len(selected),
                identity=project_identity.identity(graph._scope(rows[0]), name), basis=basis,
                workstreams=[dict(label=k, refs=streams[k]) for k in astra_projects._WORK if streams[k]],
                historical=sum(r["origin"] == "history" for r in provenance),
                confirmed=sum(r["origin"] == "confirmed" for r in provenance), evidence=provenance,
                automatic=any(plans[c["id"]]["project"].get("auto") is True for c in rows),
                aliases=list(aliases.values()),
                fields=[dict(label=k, refs=list(fields[k].values())) for k in labels if fields[k]],
                timeline=[_ref(c) for c in reversed(dated[:5])])


def project_profiles(cards, plans):
    """Input is one authorized snapshot. Candidate supports never join a profile."""
    groups, owners, spaces = defaultdict(list), defaultdict(set), set()
    for uid, card in cards.items():
        if uid != card["id"] or not _linked(card, plans.get(uid, {}), cards, plans):
            continue
        if card.get("astra"):
            card = dict(card, body=astra_projects.paragraph(card))
        name, branch = plans[uid]["project"]["name"], card["branch"]
        spaces.add(graph._scope(card)[:2])
        groups[name, branch].append(card)
        for label in (name, *_aliases(card, name)):
            owners[branch, normalize(label)].add(name)
    if len(spaces) != 1 or not all(next(iter(spaces))):
        return []
    return [_profile(name, branch, groups[name, branch], plans, owners)
            for name, branch in sorted(groups)]
