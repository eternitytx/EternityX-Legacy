"""Ephemeral neighbor search over one authorized private maintenance batch."""

from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
import json
import math

import numpy as np

from ranking import normalize, terms


@dataclass
class _Index:
    cards: dict
    scopes: dict
    titles: dict
    bodies: dict
    words: dict
    postings: dict
    vectors: dict
    bands: dict


def _scope(who, card):
    event = card["event"]
    if ((event["project"], event["owner"]) != who or event["note"] != card["id"]
            or event["revision"] != card["revision"] or event["scope"] != "private"
            or event["status"] != "active"):
        return None
    record = card["record"] or {}
    branch = card["branch"]
    keys = {normalize(k) for k in (*card["project_keys"], card["topic"], record.get("topic")) if k}
    if len(keys) > 1 or not isinstance(branch, str) or record.get("branch", branch) != branch:
        return None
    return next(iter(keys), ""), branch


def _vectors(db, store, cards):
    encoder = getattr(store, "encoder", None)
    dims = getattr(encoder, "dims", 0)
    refs = {uid: c["revision"] for uid, c in cards.items() if not c["metadata"] and not c.get("history")}
    if not refs or not dims or not getattr(encoder, "key", None):
        return {}
    if not any(r[1] == "indexdb" for r in db.execute("PRAGMA database_list")):
        return {}
    if not db.execute("SELECT 1 FROM indexdb.sqlite_master WHERE name='vectors'").fetchone():
        return {}
    # Bound storage to the title and one pooled passage vector per card.
    vectors = {}
    for uid, blob in db.execute("""
        SELECT v.id,substr(v.v,1,?) FROM json_each(?) r
        JOIN indexdb.vectors v ON v.id=r.key AND v.rev=r.value
        WHERE v.model=? AND typeof(v.v)='blob' AND length(v.v)%?=0
    """, (5 * dims * 4, json.dumps(refs), encoder.key, dims * 4)):
        if not blob:
            continue
        parts = np.frombuffer(blob, dtype="<f4").reshape(-1, dims)
        if not np.isfinite(parts).all():
            continue
        matrix = np.stack((parts[0], parts[1:].mean(axis=0) if len(parts) > 1 else parts[0]))
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        if np.isfinite(norms).all() and norms.max() > 0:
            vectors[uid] = matrix / np.maximum(norms, 1e-12)
    return vectors


def build(db, store, who, cards):
    """Build once per batch. Neither the database nor the encoder is modified."""
    idx = _Index({}, {}, {}, {}, {}, defaultdict(list), {}, {})
    for uid in sorted(cards):
        card = cards[uid]
        scope = _scope(who, card)
        if uid != card["id"] or scope is None:
            continue
        idx.cards[uid] = card
        idx.scopes[uid] = scope
        title = idx.titles[uid] = normalize(card["title"])
        text = idx.bodies[uid] = "" if card["metadata"] else normalize(card["body"][:4096])
        words = idx.words[uid] = {w for w in terms(title + " " + text) if len(w) >= 2 and not w.isdecimal()}
        for word in words:
            idx.postings[scope, word].append(uid)
        if title:
            idx.postings[scope, ("title", title)].append(uid)
        if scope[0] and card["explicit"]:
            idx.postings[scope, ("project",)].append(uid)

    idx.vectors = _vectors(db, store, idx.cards)
    if idx.vectors:
        # Four deterministic sign hashes for approximate cosine candidates.
        # Only projected bits are shared across cards, never a pairwise matrix.
        dims = next(iter(idx.vectors.values())).shape[1]
        planes = np.random.default_rng(23).standard_normal((dims, 32), dtype=np.float32)
        for uid in sorted(idx.vectors):
            bits = np.packbits(idx.vectors[uid] @ planes >= 0, axis=1)
            bands = idx.bands[uid] = sorted({("band", i, int(x)) for row in bits for i, x in enumerate(row)})
            for band in bands:
                idx.postings[idx.scopes[uid], band].append(uid)
    return idx


def neighbors(index, card, *, wide=False):
    """Return original authorized cards. A score proposes a comparison, never a fact."""
    uid = card["id"]
    if index.cards.get(uid) != card:
        return []
    scope, title, words = index.scopes[uid], index.titles[uid], index.words[uid]
    postings = index.postings
    title_words = terms(title) & words
    probes = sorted(words, key=lambda w: (w not in title_words, len(postings[scope, w]), w))
    keys = [("title", title), *probes[:32 if wide else 12], *index.bands.get(uid, ())]
    if scope[0] and card["explicit"]:
        keys.append(("project",))
    pool = set()
    limit = 10 if wide else 4
    radius = 32 if wide else 10
    for key in keys:
        ids = postings.get((scope, key), ())
        pos = bisect_left(ids, uid)
        # Retain the deterministic tie-break leaders even in dense buckets.
        pool.update(ids[:limit+1])
        pool.update(ids[max(0, pos-radius):pos+radius+1])
    pool.discard(uid)

    ranked = []
    for other in sorted(pool):
        peer = index.cards[other]
        name = index.titles[other]
        common = words & index.words[other]
        exact = bool(title and title == name)
        entity = ((card["kind"] == "entity" and len(title) >= 2
                   and (title in name or title in index.bodies[other]))
                  or (peer["kind"] == "entity" and len(name) >= 2
                      and (name in title or name in index.bodies[uid])))
        project = bool(scope[0] and card["explicit"] and peer["explicit"]
                       and not card["metadata"] and not peer["metadata"])
        semantic = 0.0
        if uid in index.vectors and other in index.vectors:
            semantic = float((index.vectors[uid] @ index.vectors[other].T).max())
        lexical = len(common) / math.sqrt(max(1, len(words) * len(index.words[other])))
        heading = len(title_words & common) / max(1, len(title_words))
        if not (exact or entity or project or len(common) >= 2 or any(len(w) >= 4 for w in common)
                or semantic >= (.78 if wide else .86) or (wide and heading > 0)):
            continue
        score = 3 * exact + 2 * entity + heading + lexical + max(0, semantic) + .35 * project
        ranked.append((-score, other))
    return [index.cards[key] for _, key in sorted(ranked)[:limit]]
