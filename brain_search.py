"""Bounded local evidence selection for anonymous planner batches. No I/O."""

from bisect import bisect_left
from heapq import nsmallest

import agent_tools
import curator_search
import project_links


def _eligible(index, cards, uid):
    card = cards.get(uid)
    return (card is not None and not card["metadata"] and card["body"].strip()
            and uid in index.scopes and index.cards.get(uid) == card)


def _features(index, uid):
    card = index.cards[uid]
    title = index.titles[uid]
    text = title + "\n" + index.bodies[uid]
    aliases = set() if project_links._EXCLUDE.search(text) else set(project_links._alias_keys(
        dict(title=title, body=index.bodies[uid])))
    event = card["event"]
    return (agent_tools._signals(title), agent_tools._signals(text), aliases,
            event.get("occurred") or event.get("received") or 0)


def _rank(index, cards, anchor, goal, allowed, excluded):
    card = cards[anchor]
    scope = index.scopes[anchor]
    head, words, aliases, when = _features(index, anchor)
    # Keep the vector shortlist. Supplement it with bounded rare-term postings
    # so ten already-covered neighbors cannot starve the next seed.
    neighbors = curator_search.neighbors(index, card, wide=True)
    order = {peer["id"]: i for i, peer in enumerate(neighbors)}
    pool = set(order)
    probes = head | aliases
    for word in nsmallest(12, probes, key=lambda w: (len(index.postings.get((scope, w), ())), w)):
        posting = index.postings.get((scope, word), ())
        pos = bisect_left(posting, anchor)
        pool.update(posting[max(0, pos-12):pos+13])

    scores = []
    for uid in pool:
        if (uid in excluded or (allowed is not None and uid not in allowed)
                or index.scopes.get(uid) != scope or not _eligible(index, cards, uid)):
            continue
        peer = cards[uid]
        other_head, other_words, other_aliases, stamp = _features(index, uid)
        shared = words & other_words
        heading = head & other_head
        alias = bool(aliases & other_words or other_aliases & words)
        exact = bool(head and index.titles[anchor] == index.titles[uid])
        project = bool(scope[0] and card["explicit"] and peer["explicit"])
        cosine = 0.0
        if anchor in index.vectors and uid in index.vectors:
            cosine = float((index.vectors[anchor] @ index.vectors[uid].T).max())
        if not (alias or exact or project or agent_tools._supported(shared)
                or (shared and cosine >= .82)):
            continue

        # Time and vector similarity refine evidence, never establish identity.
        score = (3 * exact + 2 * alias + project + min(len(shared), 6) / 6
                 + len(heading) / max(1, len(head)) + max(0, cosine)
                 + 1 / (1 + order.get(uid, 10)))
        if goal == "project":
            score += project + alias
        elif goal == "theme":
            score += len(shared) / max(1, len(words | other_words))
        elif goal in ("conflict", "evolution"):
            score += (card["kind"] == peer["kind"]) + exact
        if stamp and when:
            score += .25 / (1 + abs(when - stamp) / 86400)
        scores.append((-score, uid))
    return [uid for _, uid in sorted(scores)]


def seed(index, cards, available):
    """Keep the ordered pool's first card; never fill spare slots arbitrarily."""
    if not available or not _eligible(index, cards, available[0]):
        return []
    anchor = available[0]
    return [anchor, *_rank(index, cards, anchor, None, set(available), {anchor})[:2]]


def expand(index, cards, ids, focus, goal):
    """Only a valid one-based focus can extend a single scoped batch."""
    if (type(focus) is not int or not 1 <= focus <= len(ids) <= 5
            or goal not in ("project", "theme", "conflict", "evolution")
            or len(set(ids)) != len(ids) or not all(_eligible(index, cards, uid) for uid in ids)
            or len({index.scopes[uid] for uid in ids}) != 1):
        return []
    return _rank(index, cards, ids[focus-1], goal, None, set(ids))[:8]
