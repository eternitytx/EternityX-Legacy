"""Chinese/Latin tokenization and bounded rank fusion for the local BGE index."""

from collections import OrderedDict
import re
import time
import unicodedata

import numpy as np


def normalize(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def terms(text):
    parts = re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]+", normalize(text))
    return set(
        x
        for p in parts
        for x in ([p] if p.isascii() or len(p) == 1 else [p[i : i + 2] for i in range(len(p) - 1)])
    )


def fragments(title, body):
    """Retain the end of a long memory; avoid a silent single-context truncation."""
    yield title + " " + body[:340]
    for start in range(300, len(body) - 40, 300):
        yield title + " " + body[start : start + 340]


def excerpt_bounds(body, query, chunk, limit, *, supports=None):
    """Prefer the matched window. Keep the semantic fallback when no lexical term is present."""
    if len(body) <= limit:
        return 0, len(body)
    content_limit = limit - 2
    q = normalize(query)
    probes = terms(q)

    def score(start):
        piece = body[start : start + content_limit]
        return (
            bool(supports and supports(piece)),
            bool(q) and q in normalize(piece),
            len(terms(piece) & probes),
            -abs(start - (chunk * 300 - 75)),
        )

    candidates = {max(0, min(len(body) - content_limit, i - 75)) for i in range(0, len(body), 300)}
    best = max(candidates, key=score)
    return best, best + content_limit


def excerpt_at(body, start, end):
    return ("…" if start else "") + body[start:end] + ("…" if end < len(body) else "")


def excerpt(body, query, chunk, limit=500, *, supports=None):
    return excerpt_at(body, *excerpt_bounds(body, query, chunk, limit, supports=supports))


def lexical_features(title, body):
    return normalize(title), normalize(body), terms(title), terms(title + " " + body)


def _long_probe(wanted):
    """Exact intersection with terms(), without materializing all bigrams."""
    pairs = tuple(t for t in wanted if len(t) == 2 and not t.isascii())
    latin = any(t.isascii() for t in wanted)
    single = any(len(t) == 1 and not t.isascii() for t in wanted)

    def matched(normalized):
        hits = {p for p in pairs if p in normalized}
        if latin:
            hits.update(t for t in re.findall(r"[a-z0-9_]+", normalized) if t in wanted)
        if single:
            # A one-character term exists only for a standalone CJK run.
            hits.update(t for t in re.findall(r"(?<![\u3400-\u9fff])[\u3400-\u9fff](?![\u3400-\u9fff])",
                                              normalized) if t in wanted)
        return hits

    def probe(title, body):
        heading, content = normalize(title), normalize(body)
        title_terms = matched(heading)
        return heading, content, title_terms, title_terms | matched(content)

    return probe


_CACHE_ITEM_LIMIT = 2048


def feature_cache():
    # Store.search serializes access. Keep the previous 1024 x 2048 character
    # budget, charging at least 512 per entry to cap object overhead too.
    cache = OrderedDict()
    remaining = 1024 * 2048

    def clear():
        nonlocal remaining
        cache.clear()
        remaining = 1024 * 2048

    def features(title, body):
        nonlocal remaining
        size = max(512, len(title) + len(body))
        if size > _CACHE_ITEM_LIMIT:
            return lexical_features(title, body)
        key = (title, body)
        if key in cache:
            cache.move_to_end(key)
            return cache[key][1]
        while remaining < size:
            _, (cost, _) = cache.popitem(last=False)
            remaining += cost
        value = lexical_features(title, body)
        cache[key] = (size, value)
        remaining -= size
        return value

    features.clear = clear
    features.long_probe = _long_probe
    return features


def _identity(actor):
    return tuple(actor.get(k) for k in (
        "project", "user", "id", "client", "access", "private", "network", "auto", "expires"
    ))


def require_reader(db, actor):
    """Recheck a credential in the read snapshot, including revocation during embedding."""
    who = actor["project"], actor["user"]
    if actor["access"] not in ("studio", "read", "write"):
        raise PermissionError("缺少读取权限。")
    if not actor.get("id"):
        # Server-internal projections do not impersonate an issued client.
        if db.execute("SELECT 1 FROM members WHERE project=? AND user=?", who).fetchone():
            return
        raise PermissionError("该空间已不可用。")
    row = db.execute("""
        SELECT c.client,c.access,c.private,c.auto,c.expires,
               EXISTS(SELECT 1 FROM network_grants WHERE client_id=c.id) network
        FROM clients c JOIN members m ON m.project=c.project AND m.user=c.user
        WHERE c.project=? AND c.user=? AND c.id=? AND (c.expires=0 OR c.expires>?)
    """, (*who, actor["id"], time.time())).fetchone()
    if not row or any(row[key] != actor.get(key) for key in row.keys()):
        raise PermissionError("客户端凭证已失效或权限已变化，请重新授权。")
    return _identity(actor)


def bind_reader(db, actor, features, vectors, checked):
    """One reader's caches, used only under Store.search_gate."""

    def reset():
        vectors.snapshot = None
        vectors.reader = None
        features.reader = None
        features.clear()
        checked.clear()

    try:
        identity = require_reader(db, actor)
    except PermissionError:
        reset()
        raise
    if identity is None or vectors.reader != identity:
        reset()
        vectors.reader = identity
        features.reader = identity
        vectors.clear_local = (features.clear, checked.clear)


class VectorIndex:
    """Reuse one packed view only while the authorized IDs and revisions still match."""

    def __init__(self):
        self.snapshot = None
        self.reader = None
        self.clear_local = ()

    def _discard(self):
        if self.snapshot is not None:
            self.snapshot = None
            for clear in self.clear_local:
                clear()

    def batches(self, db, candidates, model, dims, *, reader=None):
        where, args = candidates
        source = (
            " FROM notes AS n JOIN indexdb.vectors AS v ON v.id=n.id WHERE "
            + where
            + " AND v.rev=n.revision AND v.model=? ORDER BY n.id"
        )
        params = (*args, model)
        # The caller holds one transaction across eligibility and materialization.
        keys = tuple(
            map(
                tuple,
                db.execute("SELECT n.id,n.revision,length(v.v)" + source + " LIMIT 4097", params),
            )
        )
        if not keys:
            self._discard()
            return
        # Recheck the ordered ID/revision set above even on a hit. The SQL
        # spelling itself is irrelevant only for a verified client. Unbound
        # callers stay partitioned by their exact scope.
        scope = reader if reader is not None else (where, args)
        key = (model, dims, keys, scope)
        snapshot = self.snapshot
        if snapshot is not None and key == snapshot[0]:
            yield snapshot[1]
            return
        self._discard()
        cacheable = len(keys) <= 4096 and sum(row[2] for row in keys) <= 16 * 1024**2
        records = db.execute("SELECT n.id,v.v" + source, params)
        while batch := records.fetchmany(len(keys) if cacheable else 384):
            matrices = [np.frombuffer(row[1], dtype="<f4").reshape(-1, dims) for row in batch]
            spans = [(row[0], len(matrix)) for row, matrix in zip(batch, matrices)]
            packed = spans, np.concatenate(matrices, axis=0)
            if cacheable:
                self.snapshot = key, packed
            yield packed


def rank(db, candidates, query, embedding, limit, model, features, vectors, *, trace=None, admit=None, reader=None,
         probes=(), semantic_weight=1.):
    """Eligibility has already been restricted in SQL. Never rank private rows outside that set."""
    start = time.perf_counter_ns()
    qset = terms(query)
    normalized = normalize(query)
    # Auxiliary probes never change the SQL scope, the original mandatory terms,
    # the authority of a project anchor, or the admission checks on the final passage.
    expansions = {}
    for phrase, vector in probes:
        overlap = terms(phrase) & qset
        if not overlap:
            continue
        for _, uid, sim, lex, chunk in rank(
                db, candidates, phrase, vector, 12, model, features, vectors, reader=reader):
            if lex and sim >= .52 and sim > expansions.get(uid, (0,))[0]:
                expansions[uid] = (sim, chunk, overlap)
    boolean = " OR ".join('"' + term + '"' for term in sorted(qset)[:64])
    lexical = {}
    if boolean:
        sql, args = candidates
        sql = (
            "SELECT n.id,n.title,n.body FROM notes AS n WHERE "
            + sql
            + " AND n.id IN (SELECT id FROM keywords WHERE keywords MATCH ?)"
        )
        # Only the default Store cache opts in. Ask's custom feature function
        # and large queries keep their original behavior.
        can_probe = len(qset) <= 64 and getattr(features, "long_probe", None) is _long_probe
        probe = None
        for uid, title, body in db.execute(sql, (*args, boolean)):
            extract = features
            if can_probe and len(title) + len(body) > _CACHE_ITEM_LIMIT:
                if probe is None:
                    probe = _long_probe(qset)
                extract = probe
            heading, content, title_terms, all_terms = extract(title, body)
            exact = normalized in heading
            literal = normalized in content
            coverage = len(qset & all_terms) / len(qset)
            title_match = len(qset & title_terms) / len(qset)
            lexical[uid] = (
                0.12 + 0.18 * coverage + 0.14 * title_match + 0.34 * exact + 0.19 * literal
            )
    lex_done = time.perf_counter_ns()
    scanned = 0
    scored = []
    topics = []
    priority = getattr(admit, "priority", {})
    requested = {}
    if reader is None:
        reader = getattr(features, "reader", None)
    for spans, matrix in vectors.batches(db, candidates, model, len(embedding), reader=reader):
        scanned += len(spans)
        similarity = np.einsum("ij,j->i", matrix, embedding, optimize=False)
        offset = 0
        for uid, size in spans:
            title_sim = float(similarity[offset])
            matches = similarity[offset + 1 : offset + size]
            chunk = int(np.argmax(matches)) if size > 2 else 0
            sim = float(matches[chunk])
            offset += size
            lex = lexical.get(uid, 0)
            extra = expansions.get(uid)
            if extra and lex and sim >= .28 and extra[0] > sim and uid not in priority:
                title, body = db.execute("SELECT title,body FROM notes WHERE id=?", (uid,)).fetchone()
                if terms(title + " " + body) & extra[2]:
                    sim, chunk = .45 * sim + .55 * extra[0], extra[1]
                    if trace is not None:
                        trace["reranked"] = trace.get("reranked", 0) + 1
            hit = (sim + lex, uid, sim, bool(lex), chunk)
            if uid in priority:
                requested[uid] = hit
            if title_sim >= 0.52:
                topics.append((title_sim, hit))
            if not lex and sim < 0.52:
                continue
            if 0 < lex < 0.17 and sim < 0.36:
                continue
            scored.append(hit)
    # Preserve the best passage and interleave distinct title matches.
    # The original passage score still gates automatic context inclusion.
    scored_at = time.perf_counter_ns()
    scored.sort(reverse=True)
    topics.sort(reverse=True)
    cutoff = scored[0][0] - 0.35 if scored else 0
    # Only change the order. Keep the original passage scores and baseline
    # cutoff for every evidence, identifier, stage and permission check.
    if semantic_weight != 1.:
        scored.sort(key=lambda hit: hit[0] + (semantic_weight - 1.) * hit[2], reverse=True)
    # Automatic context checks the original record before spending a slot.
    # Continue the same streams after a rejection, without a new SQL/vector search.
    pool = scored if admit else scored[:limit]
    passages = (r for r in pool if r[3] or r[0] >= cutoff)
    headings = (r for _, r in topics)
    if trace is not None:
        # The admission budget can now reserve space for actual candidates
        # without clipping a sole match to accommodate nonexistent neighbors.
        trace["candidates"] = len({hit[1] for hit in scored}.union(requested, (hit[1] for _, hit in topics)))
    seen = set()
    result = []
    # A verified project reference may be present only in metadata. Never
    # invent a similarity score or a lexical match for such a reference.
    for uid in priority:
        if len(result) == limit or getattr(admit, "exhausted", False):
            break
        if uid in requested:
            seen.add(uid)
            if admit(requested[uid]):
                result.append(requested[uid])
    while len(result) < limit and not getattr(admit, "exhausted", False):
        before = len(result)
        for stream in (passages, headings):
            for hit in stream:
                if hit[1] not in seen:
                    seen.add(hit[1])
                    if admit is not None and not admit(hit):
                        if getattr(admit, "exhausted", False):
                            break
                        continue
                    result.append(hit)
                    break
            if len(result) == limit or getattr(admit, "exhausted", False):
                break
        if len(result) == before:
            break
    fill_spare = getattr(admit, "fill_spare", None)
    if fill_spare is not None and len(result) < limit:
        result.extend(fill_spare(limit - len(result)))
    if trace is not None:
        # Passage and heading candidates overlap. Count each note only once.
        trace.update(
            indexed=scanned, lexical=len(lexical), passages=len(scored), headings=len(topics),
            ranked=len(seen),
            lexical_us=(lex_done - start) // 1000,
            scoring_us=(scored_at - lex_done) // 1000,
            ranking_us=(time.perf_counter_ns() - scored_at) // 1000 - trace.get("screen_us", 0),
        )
    return result
