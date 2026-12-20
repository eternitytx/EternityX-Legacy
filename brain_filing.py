"""Local projection of numbered decisions over a revalidated curator snapshot."""
from collections import Counter
import re
import unicodedata

import agent_routing
import atlas
import curator_discovery as discovery
import curator_filing as filing
import curator_graph as graph
import history_concepts
import managed_evidence
import project_links
from ranking import normalize

_PRODUCT = re.compile(
    r"(?<![a-z0-9])(?:Apple Watch|AirPods|iPhone|iPad|MacBook|Mac mini|Vision Pro|"
    r"Recall|Codex|Hermes|PostgreSQL|SQLite|Docker|Kubernetes|Redis|GitHub|Figma)"
    r"(?: (?:Pro|Plus|Max|Ultra|Air|Mini|Series|SE|[0-9]{1,2})){0,3}(?![a-z0-9])", re.I)
_ACTIONS = atlas.ACTIONS | {"设计", "学习", "评估", "构建", "编译", "登录", "提醒", "反馈", "审核"}
_BLOCK = {"locked", "manual", "excluded", "conflict", "conflicts"}
_DECISIONS = {"file", "candidate", "review", "hold"}


def _text(card):
    text = unicodedata.normalize("NFKC", card["title"] + "\n" + card["body"])
    return re.sub(r"(?<= )/(?= )", " ", text)


def _names(card, text):
    names = []
    if card.get("explicit"):
        names.append(card.get("topic", ""))
    names.extend(discovery._leads(text))
    for name in names:
        if (name and discovery._key(name) and graph._mentions(normalize(name), text)
                and not filing._private(name) and not re.fullmatch(r"[A-Z][a-z]+ [A-Z][a-z]+", name)):
            yield name


def topics(card):
    """The model and the reader must see the same 1-based menu, independent of plans."""
    if card.get("metadata") or not card.get("body", "").strip() or any(card.get(k) for k in _BLOCK):
        return []
    text = _text(card)
    if filing._private(text) or agent_routing._DANGER.search(normalize(text)):
        return []
    if card.get("history") == "concepts":
        labels = [card["title"], *card["body"].split("、")]
        if all(v.casefold() in history_concepts._INDEX for v in labels):
            return labels[:6]
        return []
    names = (list(_names(card, text)) if not card.get("history")
             and not project_links._EXCLUDE.search(text) else [])
    options = names + [m[0] for m in _PRODUCT.finditer(text)]
    options.extend(label for label, pattern in filing._SUBJECTS if re.search(pattern, text, re.I))
    options.extend(t for t in atlas.TERMS.findall(text) if t not in _ACTIONS)
    unique = {}
    for label in options:
        unique.setdefault(normalize(label), label)
    return list(unique.values())[:6]


def eligible(card, plan):
    return (graph._valid(card) and not card["metadata"] and not plan.get("metadata")
            and card["body"].strip() and not filing._private(_text(card))
            and not agent_routing._DANGER.search(normalize(_text(card)))
            and not any((plan.get("project") or {}).get(k) for k in _BLOCK)
            and not any(row.get(k) for row in (card, plan) for k in _BLOCK)
            and card.get("bucket") != "review" and card["event"].get("source") not in ("assistant", "model")
            and plan.get("model") not in ("conflict", "declined", "pending", "queued", "rejected")
            and not {"hold", "review", "reject", "locked"}.intersection(plan.get("steps", ()))
            and not plan.get("brain"))


def _pair(a, b):
    if (graph._scope(a) != graph._scope(b) or normalize(a["body"]) == normalize(b["body"])
            or any(a["event"].get(k) and a["event"][k] == b["event"].get(k)
                   for k in ("id", "batch", "source_event"))):
        return False
    return not any(project_links._EXCLUDE.search(_text(n)) for n in (a, b)) and not (
        agent_routing._conflicts([a, b], {"findings": []}))


def _candidate(card, peer, plan, selected):
    if (card.get("history") or peer.get("history") or card.get("record")
            or card.get("explicit") or plan.get("model") == "accepted"
            or (plan.get("project") or {}).get("state") == "linked"):
        return None
    # Derive a proposal from this pair alone. Neither existing automatic
    # paths nor another decision in this response can supply a vote.
    pair = {n["id"]: n for n in (card, peer)}
    proposal = discovery.discover(pair, {k: {} for k in pair}).get(card["id"])
    if not proposal and discovery._usable(card, {}) and discovery._usable(peer, {}):
        proposal = graph.project(card, [peer])
    if not proposal or peer["id"] not in proposal["supports"]:
        return None
    name = proposal["name"]
    old = plan.get("project") or {}
    if (not discovery._key(name) or filing._private(name)
            or selected and normalize(name) != normalize(selected)
            or old and (old.get("manual") or old.get("locked") or normalize(old["name"]) != normalize(name))):
        return None
    return dict(name=name, state="candidate", auto=True, supports=[peer["id"]],
                reason="本条项目线索与另一条记录相符，归属待核对")


def _file(plan, card, selected, peer, options):
    paths = plan.get("paths", [])
    primary = next((p for p in paths if p[:2] == ["专题", selected]), None)
    first = [primary or ["专题", selected, filing._KIND.get(card["kind"], "事实")]]
    if peer:
        other = next((v for v in options[peer] if v not in options[card["id"]]), "")
        if other:
            first.append(["专题", selected, "关联专题", other])
    # Keep linked project paths within the existing five-path limit.
    remaining = [p for p in paths if p not in first]
    remaining.sort(key=lambda path: path[0] != "项目")
    plan["paths"] = (first + remaining)[:5]
    plan["themes"] = [selected] + [v for v in plan.get("themes", []) if v != selected]


def apply(cards, plans, ids, verdict):
    """Overlay only valid decisions. Callers own the copied plans and persistence."""
    rows = verdict.get("decisions") if isinstance(verdict, dict) else None
    if (not isinstance(rows, list) or not 1 <= len(ids) <= 5 or len(set(ids)) != len(ids)
            or len(rows) > len(ids) or any(uid not in cards or uid not in plans
                or cards[uid]["id"] != uid for uid in ids)):
        return set()
    usable = {uid for uid in ids if eligible(cards[uid], plans[uid])}
    options = {uid: topics(cards[uid]) for uid in usable}
    counts = Counter(r["source"] for r in rows if isinstance(r, dict) and type(r.get("source")) is int)
    applied = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"source", "peer", "action", "topic"}:
            continue
        i, j, t, action = row["source"], row["peer"], row["topic"], row["action"]
        if (not all(type(x) is int for x in (i, j, t)) or not 1 <= i <= len(ids)
                or counts[i] != 1 or not 0 <= j <= len(ids) or j == i
                or not isinstance(action, str) or action not in _DECISIONS):
            continue
        uid = ids[i-1]
        if uid not in usable or not 0 <= t <= len(options[uid]):
            continue
        card, plan = cards[uid], plans[uid]
        selected = options[uid][t-1] if t else ""
        peer = ids[j-1] if j else ""
        if peer and (peer not in usable or not _pair(card, cards[peer])):
            peer = ""
        if action == "file":
            if not selected:
                continue
            if peer and not (selected in options[peer] or managed_evidence.explicit_relation([card, cards[peer]])):
                peer = ""
            _file(plan, card, selected, peer, options)
            if "file" not in plan.get("steps", ()):
                plan["steps"] = [*plan.get("steps", ()), "file"]
        elif action == "candidate":
            proposal = _candidate(card, cards[peer], plan, selected) if peer else None
            if not proposal:
                continue
            plan["project"] = proposal
            plan["steps"] = [s for s in plan.get("steps", []) if s not in ("keep", "candidate")] + ["candidate"]
        else:
            selected = peer = ""
        if peer:
            ref = dict(id=peer, revision=cards[peer]["revision"])
            if ref not in plan.get("supports", []):
                plan["supports"] = [*plan.get("supports", []), ref]
        plan["brain"] = dict(action=action, topic=selected, peer=peer)
        applied.add(uid)
    return applied
