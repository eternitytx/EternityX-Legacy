"""Pure projections over already-authorized cards. No storage or model access."""
from collections import defaultdict
import re
import unicodedata

import agent_routing
import atlas
import automatic
import catalog_classify
import evolution
import managed_evidence
import project_discovery
import project_evidence
import project_links
from ranking import normalize


def _fields(card):
    title = unicodedata.normalize("NFKC", card["title"]).strip()
    if card.get("metadata"):
        return title, title
    receipt = (card.get("record") or {}).get("evidence", "")
    return title, "\n".join((title, card["body"], receipt))


def facets(card):
    """Only fixed vocabulary is emitted. Reserve room for a work facet."""
    _, text = _fields(card)
    terms = list(dict.fromkeys(atlas.TERMS.findall(text)))
    roles = [label for label, pattern in project_discovery.FACETS if re.search(pattern, text)]
    return (terms[:3] + roles + terms[3:])[:4]


def _scope(card):
    event = card["event"]
    return event.get("project"), event.get("owner"), card["branch"]


def _valid(card):
    event = card["event"]
    return (event.get("note", card["id"]) == card["id"]
            and event.get("revision", card["revision"]) == card["revision"]
            and event.get("scope", "private") == "private" and event.get("status", "active") == "active"
            and card.get("decision") != "reject" and not card.get("excluded")
            and isinstance(card.get("branch"), str))


def _name(value):
    key = normalize(value)
    if (not 2 <= len(key) <= 40 or not re.fullmatch(r"[\w. +\-]+", key) or key.isdigit()
            or key in atlas.GENERIC or key in evolution._GENERIC or project_discovery.SKIP.fullmatch(key)
            or evolution._GENERIC_CN.fullmatch(key) or managed_evidence.ambiguous_subject(key)
            or evolution._ATTRIBUTION.search(key) or not atlas.TERMS.sub("", key).strip()):
        return ""
    return key


def _mentions(key, text):
    return bool(key and re.search(r"(?<![a-z0-9_-])" + re.escape(key) + r"(?![a-z0-9_-])", normalize(text)))


def _clues(card):
    if not _valid(card) or card.get("conflict") or card.get("conflicts"):
        return None
    title, text = _fields(card)
    meta = card.get("metadata")
    record = {} if meta else card.get("record") or {}
    branch = project_evidence.branch_of(dict(title="", body=text))
    if (branch is None or branch and branch != card["branch"]
            or record.get("branch", card["branch"]) != card["branch"]
            or agent_routing._DANGER.search(normalize(text)) or automatic._OVERRIDE.search(normalize(text))):
        return None
    # A dossier is an existing assignment. Never replace it with a peer guess.
    official = record.get("topic", "").strip()
    if official:
        return (official, True, set(), text) if len(official) <= 80 and official.isprintable() else None
    if card.get("locked"):
        saved = card.get("topic", "")
        if meta or card.get("bucket") != "project" or not _name(saved):
            return None
        return saved, True, set(), text
    if (project_links._EXCLUDE.search(text) or automatic._TENTATIVE.search(text)
            or evolution._ATTRIBUTION.search(text) or re.search("多个项目|跨项目|存在冲突|待核对", text)
            or not meta and (card.get("bucket") == "review" or agent_routing._conflicts([card], {"findings": []}))):
        return None
    text = evolution._BRANCH.sub(" ", text)
    title = evolution._BRANCH.sub(" ", title)
    keys = set() if meta else {normalize(v) for v in card["project_keys"] if v}
    subject = "" if meta else card["topic"]
    if subject:
        keys.add(normalize(subject))
    declared = set()
    for line in re.split(r"[。；;，,\n]", text):
        for match in [project_discovery.PREFIX.match(line.strip()), *project_discovery.EXPLICIT.finditer(line)]:
            if match:
                declared.add(match[1].strip())
    keys.update(normalize(name) for name in declared)
    if len(keys) > 1 or len(declared) > 1:
        return None
    direct = next(iter(declared), subject if not meta and card["explicit"] else "")
    if direct and (not _name(direct) or catalog_classify._other_project(normalize(text), normalize(direct))):
        return None
    if not direct and card["kind"] in ("preference", "entity") and not meta:
        return None
    distinctive = set()
    for word, strength in evolution._topic_terms(title):
        if strength and _name(word) and not word.endswith("项目"):
            found = re.search(re.escape(word), title, re.I)
            if found:
                distinctive.add(found[0])
    return direct, bool(direct and not meta and card["explicit"]), distinctive, text


def _time(card):
    event = card["event"]
    return event.get("occurred") or event.get("received") or 0


def project(card, peers):
    """A repeated title or alias is a lead, not an authoritative assignment."""
    own = _clues(card)
    if not own:
        return None
    name, established, terms, text = own
    if established and (card.get("record") or card.get("locked")):
        return dict(name=name, state="linked", supports=[], reason="沿用已有项目档案或锁定归属")

    matches = defaultdict(list)
    strong = defaultdict(set)
    names = {}
    if name:
        names[normalize(name)] = name
    own_terms = {normalize(t): t for t in terms}
    seen = {card["id"]}
    for peer in sorted(peers, key=_time, reverse=True):
        uid = peer["id"]
        if uid in seen or _scope(peer) != _scope(card):
            continue
        seen.add(uid)
        info = _clues(peer)
        if not info:
            continue
        other, certain, words, material = info
        key = _name(other) if other else ""
        if key:
            literal = _mentions(key, text)
            alias = certain and any(_mentions(_name(a), text) for a in project_links._ALIAS.findall(material))
            if not literal and not alias:
                continue
            names.setdefault(key, other)
            matches[key].append(uid)
            if certain and literal and len(matches[key]) <= 3:
                event = peer["event"]
                strong[key].add(event.get("batch") or event.get("source_event") or normalize(material))
        elif not name:
            for word in {normalize(t) for t in words} & own_terms.keys():
                names.setdefault(word, own_terms[word])
                matches[word].append(uid)
    if len(names) != 1:
        return None
    key, label = next(iter(names.items()))
    linked = established or (not card.get("metadata") and bool(name) and len(strong[key]) >= 2)
    return dict(name=label, state="linked" if linked else "candidate", supports=matches[key][:3],
                reason="当前记录有明确且唯一的项目依据" if linked else
                       "具名线索与同范围记录相符，待核对" if matches[key] else "标题或正文明确提及项目，待核对")


def chronology(cards_list):
    """Prefer recent diversity within a bounded window. Emit oldest first."""
    latest = {}
    for card in cards_list:
        uid = card["id"]
        if uid not in latest or card["revision"] > latest[uid]["revision"]:
            latest[uid] = card
    if len({_scope(c) for c in latest.values() if _valid(c)}) > 1:
        return []
    recent = sorted((c for c in latest.values() if _valid(c) and _time(c) > 0),
                    key=lambda c: (_time(c), c["id"]), reverse=True)[:15]
    kinds, selected = set(), set()
    for card in recent:
        if card["kind"] not in kinds and len(selected) < 5:
            kinds.add(card["kind"])
            selected.add(card["id"])
    for card in recent:
        if len(selected) == 5:
            break
        selected.add(card["id"])
    return [c["id"] for c in reversed(recent) if c["id"] in selected]


def anchors(cards):
    """Exact local names bridge unnamed records to explicit projects, never two named scopes."""
    result = defaultdict(list)
    for card in cards.values():
        if card["metadata"] or not card["explicit"]:
            continue
        details = _clues(card)
        if not details or not details[1]:
            continue
        name, _, _, material = details
        for value in (name, *project_links._ALIAS.findall(material)):
            key = _name(value)
            if key:
                result[card["branch"], key].append(card)
    return result


def references(anchors, card):
    if card["explicit"] or card["project_keys"]:
        return []
    _, text = _fields(card)
    if project_links._EXCLUDE.search(text):
        return []
    matches = {}
    for (branch, key), candidates in anchors.items():
        if branch == card["branch"] and _mentions(key, text):
            for other in candidates[:3]:
                matches[other["id"]] = other
    return list(matches.values())
