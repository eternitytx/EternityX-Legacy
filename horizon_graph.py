"""Cross-run candidate graph. Only original private cards supply signals."""

from collections import defaultdict
from heapq import nsmallest
import re

import numpy as np

import agent_tools
import brain_search
import curator_graph
import project_links
from ranking import normalize, terms


_GOALS = ("theme", "project", "conflict", "evolution")


def _scope(index, cards, batches, uid):
    if not batches.get(uid) or not brain_search._eligible(index, cards, uid):
        return None
    card = cards[uid]
    event = card["event"]
    if (not curator_graph._valid(card) or event.get("source") in ("model", "assistant")
            or card.get("bucket") == "review" or card.get("conflict") or card.get("conflicts")):
        return None
    return (event["project"], event["owner"], index.scopes[uid], agent_tools.group(card["record"]))


def _origins(card):
    event = card["event"]
    keys = {("body", re.sub(r"\s+", "", normalize(card["body"])).rstrip("。.!！"))}
    for field in ("id", "source_event"):
        if event.get(field):
            keys.add(("event", event[field]))
    # A historical import envelope can contain many distinct original events.
    if event.get("batch") and event.get("source") != "historical":
        keys.add(("turn", event["batch"]))
    return keys


class _Group:
    """Query-local features. Never keep a square matrix of pairwise scores."""

    def __init__(self, index, cards, batches, ids):
        self.index, self.cards, self.batches = index, cards, batches
        self.ids = sorted(ids)
        self.origins = {uid: _origins(cards[uid]) for uid in self.ids}
        self.features = {}
        self.vector_ids = [uid for uid in self.ids if uid in index.vectors]
        self.matrix = np.stack([index.vectors[uid] for uid in self.vector_ids]) if self.vector_ids else None

    def features_for(self, uid):
        if uid not in self.features:
            self.features[uid] = brain_search._features(self.index, uid)
        return self.features[uid]

    def ranked(self, uid, goal):
        idx, cards = self.index, self.cards
        src = cards[uid]
        head, words, aliases, when = self.features_for(uid)
        scope = idx.scopes[uid]
        eligible = {v for v in self.ids if self.batches[v] != self.batches[uid]
                    and self.origins[uid].isdisjoint(self.origins[v])}
        if not eligible:
            return []

        # Filter the run and origin before truncation. A local top-k dominated
        # by a single run must not hide a paraphrase in a different one.
        cosine = {}
        if uid in idx.vectors:
            sims = self.matrix @ idx.vectors[uid].T
            best = sims.max(axis=(1, 2))
            cosine = {v: float(s) for v, s in zip(self.vector_ids, best) if v in eligible}
        leaders = {}
        for v, score in cosine.items():
            run = self.batches[v]
            if run not in leaders or score > cosine[leaders[run]]:
                leaders[run] = v
        pool = set(nsmallest(32, leaders.values(), key=lambda v: (-cosine[v], v)))
        probes = head | words | {t for alias in aliases for t in terms(alias)}
        for word in nsmallest(24, probes, key=lambda w: (
                w not in head and w not in aliases, len(idx.postings.get((scope, w), ())), w)):
            pool.update(v for v in idx.postings.get((scope, word), ()) if v in eligible)
        if scope[0] and (src["explicit"] or src["record"]):
            pool.update(v for v in eligible if cards[v]["explicit"] or cards[v]["record"])

        ranked = []
        for v in sorted(pool):
            peer = cards[v]
            other_head, other_words, other_aliases, stamp = self.features_for(v)
            shared = words & other_words
            semantic = cosine.get(v, 0.0)
            exact = bool(head and idx.titles[uid] == idx.titles[v])
            project = bool(src["record"] or (scope[0] and src["explicit"] and peer["explicit"]))
            alias = (any(curator_graph._mentions(a, idx.titles[v] + "\n" + idx.bodies[v]) for a in aliases)
                     or any(curator_graph._mentions(a, idx.titles[uid] + "\n" + idx.bodies[uid])
                            for a in other_aliases))
            if alias and any(project_links._EXCLUDE.search(project_links._text(c)) for c in (src, peer)):
                alias = False
            # A strong vector can retrieve a synonym without any shared words.
            # A date, category, or weak lexical overlap alone cannot add an edge.
            if not (alias or project or exact or semantic >= .88 or (shared and semantic >= .76)
                    or agent_tools._supported(shared)):
                continue
            overlap = len(shared) / max(1, len(words | other_words))
            heading = len(head & other_head) / max(1, len(head | other_head))
            score = 2 * alias + exact + project + heading + overlap + 2 * max(0, semantic)
            if goal == "project":
                score += project + alias
            elif goal == "theme":
                score += overlap
            elif goal in ("conflict", "evolution"):
                score += exact + .5 * (src["kind"] == peer["kind"])
            if when and stamp:
                score += .2 / (1 + abs(when - stamp) / 86400)
            ranked.append((-score, v))

        seen, runs, out = set(), set(), []
        for _, v in sorted(ranked):
            if self.batches[v] in runs or not seen.isdisjoint(self.origins[v]):
                continue
            seen.update(self.origins[v])
            runs.add(self.batches[v])
            out.append(v)
            if len(out) == 12:
                break
        return out


def neighbors(index, cards, batches, focus, goal):
    """Rank independent primary runs, without reading their model decisions."""
    if goal not in _GOALS:
        return []
    key = _scope(index, cards, batches, focus)
    if key is None:
        return []
    ids = [uid for uid in batches if _scope(index, cards, batches, uid) == key]
    return _Group(index, cards, batches, ids).ranked(focus, goal)


def components(index, cards, batches):
    """Weakly connected groups of cross-run edges; membership is not evidence."""
    groups = defaultdict(list)
    for uid in batches:
        key = _scope(index, cards, batches, uid)
        if key is not None:
            groups[key].append(uid)
    edges = defaultdict(set)
    for ids in groups.values():
        if len({batches[uid] for uid in ids}) < 2:
            continue
        # Copies must not re-enter a component via a third, unrelated origin.
        unique, origins = [], set()
        for uid in sorted(ids):
            keys = _origins(cards[uid])
            if origins.isdisjoint(keys):
                unique.append(uid)
                origins.update(keys)
        group = _Group(index, cards, batches, unique)
        for uid in group.ids:
            for v in group.ranked(uid, "theme"):
                edges[uid].add(v)
                edges[v].add(uid)
    seen, result = set(), []
    for uid in sorted(edges):
        if uid in seen:
            continue
        stack, part = [uid], []
        while stack:
            v = stack.pop()
            if v in seen:
                continue
            seen.add(v)
            part.append(v)
            stack.extend(edges[v] - seen)
        result.append(sorted(part))
    return result
