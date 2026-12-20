"""Rebuild a private navigable taxonomy from the current authorized snapshot."""
from collections import defaultdict
import re

import agent_routing
import atlas
import brain_filing
import curator_filing as filing
import curator_graph as graph
import evolution
from ranking import normalize

_ROOT = "知识分类"
_STOP = atlas.GENERIC | atlas.ACTIONS | {"知识分类", "其他", "通用", "事项", "资料", "相关内容"}
_BLOCK = ("locked", "manual", "excluded", "conflict", "conflicts")


def _live(card, plan):
    if (not graph._valid(card) or card.get("bucket") == "review"
            or not all(graph._scope(card)[:2])
            or any(row.get(key) for row in (card, plan, plan.get("project") or {}) for key in _BLOCK)
            or plan.get("metadata", card["metadata"]) != card["metadata"]
            or plan.get("model") in ("conflict", "declined", "pending", "queued", "rejected")
            or (plan.get("brain") or {}).get("action") in ("review", "hold")
            or set(plan.get("steps", ())) & {"hold", "review", "reject", "locked"}
            or card["event"].get("source") in ("assistant", "model")):
        return None
    if card["metadata"]:
        card = dict(card, body="", record=None, topic="", explicit=False, project_keys=[])
    text = normalize(card["title"] + "\n" + card["body"])
    if not text or filing._private(text, calendar=bool(card.get("astra"))) or agent_routing._DANGER.search(text):
        return None
    return card


def _independent(cards):
    seen = set()
    for card in cards:
        event = card["event"]
        body = re.sub(r"[\W_]+", "", normalize(card["body"] or card["title"]))
        keys = {(k, event[k]) for k in ("id", "batch", "source_event") if event.get(k)}
        keys.add(("content", body))
        if not body or keys & seen:
            continue
        seen.update(keys)
        yield card


def _key(label):
    if not isinstance(label, str):
        return ""
    key = normalize(label)
    if (not 2 <= len(key) <= 40 or key in _STOP or key in evolution._GENERIC
            or evolution._GENERIC_CN.fullmatch(key) or not re.fullmatch(r"[\w .+#-]+", key)
            or not any(c.isalpha() for c in key) or filing._private(key)):
        return ""
    return key


def _shared(cards):
    import horizon_terms

    # Only vocabulary comes from the extractor. Rebuild every membership
    # from permitted fields, never from paths, model labels or old peer refs.
    terms = horizon_terms.shared(cards, limit=None)
    if isinstance(terms, dict) and set(terms) <= {n["id"] for n in cards}:
        terms = (t for labels in terms.values() for t in labels)
    labels = {}
    for term in terms:
        key = _key(term)
        if key:
            labels.setdefault(key, term.strip())
    return labels


def _matches(card, keys):
    text = normalize(card["title"] + "\n" + card["body"])
    return {k for k in keys if graph._mentions(k, text)}


def _local(group):
    rows = list(_independent(group))
    if len(rows) < 2:
        return
    labels = _shared(rows)
    members = defaultdict(set)
    by_id = {}
    # Avoid scanning the complete vocabulary for every document.
    prefixes = defaultdict(list)
    for term in labels:
        prefixes[term[:2]].append(term)
    for card in rows:
        uid = card["id"]
        text = normalize(card["title"] + "\n" + card["body"])
        candidates = {term for i in range(len(text)-1) for term in prefixes.get(text[i:i+2], ())}
        by_id[uid] = _matches(card, candidates)
        for term in by_id[uid]:
            members[term].add(uid)
    # A domain term inside two independent compounds can be a natural
    # parent even when too short to qualify as an open-domain leaf.
    # Use literal word boundaries, never an arbitrary shared substring.
    families = defaultdict(set)
    for term, ids in members.items():
        if len(ids) < 2:
            continue
        for word in atlas.TERMS.findall(term):
            if (word != term and _key(word) and word not in brain_filing._ACTIONS
                    and (term.startswith(word) or term.endswith(word))):
                families[word].add(term)
    broader = defaultdict(set)
    for word, children in families.items():
        if len(children) < 2:
            continue
        support = set().union(*(members[t] for t in children))
        if any(members[t] == support for t in children):
            continue
        labels.setdefault(word, word)
        for term in children:
            broader[term].add(word)
    # Specialize a broader phrase only when *all* the narrower evidence
    # also supports that parent. Never fabricate a hierarchy from a single hit.
    for child, refs in members.items():
        if len(refs) < 2:
            continue
        parents = [t for t in by_id[min(refs)] if refs < members[t]]
        # A repeated footer on every card is weaker than a literal family.
        literal = [t for t in parents if t in child]
        parent = min(literal, key=lambda t: (-len(t), t), default=None)
        if not parent and broader[child]:
            parent = min(broader[child], key=lambda w: (-len(families[w]), -len(w), w))
        if not parent:
            parent = min(parents, key=lambda t: (len(members[t]), len(t), t), default=None)
        yield (parent, child) if parent else (child,), refs, labels


def _verified(path, rows):
    if (not isinstance(path, list) or not 1 <= len(path) <= 3 or any(c["metadata"] for c in rows)
            or len(list(_independent(rows))) != len(rows)):
        return False
    keys = [_key(label) for label in path]
    if not all(keys) or len(set(keys)) != len(keys):
        return False
    # The upstream protocol has verified the vocabulary. Check again that
    # every level and every referenced card contributes original evidence.
    hits = [_matches(c, keys) | ({normalize(t) for t in brain_filing.topics(c)} & set(keys))
            for c in rows]
    return all(hits) and set.union(*hits) == set(keys)


def apply(cards, plans, decisions):
    """Append paths to copied plans, returning only revision locators and labels."""
    live, scopes = {}, defaultdict(list)
    for uid in sorted(cards):
        if uid not in plans or uid != cards[uid]["id"]:
            continue
        card = _live(cards[uid], plans[uid])
        if card:
            live[uid] = card
            scopes[graph._scope(card)].append(card)

    paths = {}

    def add(scope, path, refs, origin):
        key = scope, tuple(normalize(t) for t in path)
        if key in paths and paths[key][0] != origin:
            return
        _, _, ids = paths.setdefault(key, (origin, list(path), set()))
        ids.update(refs)

    for decision in decisions:
        if not isinstance(decision, dict):
            continue
        ids, path = decision.get("ids"), decision.get("path")
        if (not isinstance(ids, list) or not 2 <= len(ids) <= 5
                or any(not isinstance(uid, str) or uid not in live for uid in ids) or len(set(ids)) != len(ids)):
            continue
        rows = [live[uid] for uid in ids]
        if len({graph._scope(c) for c in rows}) == 1 and _verified(path, rows):
            add(graph._scope(rows[0]), [v.strip() for v in path], ids, "astra")
    for scope, group in scopes.items():
        for keys, refs, labels in _local(group):
            add(scope, [labels[k] for k in keys], refs, "local")

    result, counts = [], defaultdict(int)
    ordered = sorted(paths.values(), key=lambda p: (p[0], -len(p[1]), -len(p[2]), p[1]))
    for origin, labels, ids in ordered:
        rows = list(_independent(live[uid] for uid in sorted(ids) if origin == "astra" or counts[uid] < 2))
        if len(rows) < 2 or agent_routing._conflicts(rows, {"findings": []}):
            continue
        if origin == "astra" and not _verified(labels, rows):
            continue
        path = [_ROOT, *labels]
        refs = []
        for card in rows:
            uid = card["id"]
            refs.append(dict(id=uid, revision=card["revision"]))
            current = plans[uid].setdefault("paths", [])
            if path not in current:
                current.append(path.copy())
            if origin == "local":
                counts[uid] += 1
        result.append(dict(path=path, refs=refs, origin=origin))
    return result
