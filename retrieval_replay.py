"""Private, offline known-item retrieval trials on current revisions.

A synthetic question asks for a distinctive heading or pair of cues. Its expected
revision is known before ranking. Neither a hit, a write nor a model response
labels a human query. The caller retains only refs, group ids and counts.
"""

from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
import json
import re

import agent_tools
import ask_routes
import astra_daily
import atlas
import automatic
import automation_policy
import brain_filing
import catalog_source
import context_plan
import daily_full
import daily_sources
import evolution
from file_guard import local_scan
import history_concepts
import horizon_terms
import lookup_plan
import managed_evidence
from memory import digest
import memory_events
import project_discovery
import ranking
import retrieval_paths

_LIMIT = 32
_MAX_SCAN = 768


@dataclass(frozen=True)
class Sample:
    ref: tuple
    group: str
    query: str = field(repr=False)
    cues: tuple = field(default=(), repr=False)


# Recheck revocable metadata both in the experiment and on every optimized read.
# No question, body, title or embedding is fetched by live(). The caller also
# binds the effective schedule, source grants, model and project exceptions.
_META = """
SELECT n.id,n.revision,n.created,e.source,e.client,e.batch,l.policy,d.topic
FROM notes n JOIN members m ON m.project=n.project AND m.user=n.owner
JOIN memory_events e ON e.note=n.id AND e.revision=n.revision AND e.scope=n.scope
 AND e.status=n.status AND e.project=n.project AND e.owner=n.owner
JOIN indexdb.vectors v ON v.id=n.id AND v.rev=n.revision AND v.model=?
LEFT JOIN evolution_life l ON l.project=n.project AND l.owner=n.owner
 AND l.note=n.id AND l.revision=n.revision
LEFT JOIN discovery_index d ON d.project=n.project AND d.owner=n.owner
 AND d.note=n.id AND (d.revision=n.revision OR d.decision='reject')
WHERE n.project=? AND n.owner=? AND n.scope='private' AND n.status='active'
 AND e.source IN ('studio','learning','writer','historical')
 AND coalesce(d.decision,'')<>'reject'
 AND NOT EXISTS(SELECT 1 FROM agent_private p WHERE p.note=n.id AND p.project=n.project AND p.owner=n.owner)
 AND NOT EXISTS(SELECT 1 FROM catalog_exclusions c WHERE c.project=n.project AND c.owner=n.owner
    AND c.note=n.id AND c.revision=n.revision)
 AND NOT EXISTS(SELECT 1 FROM atlas_entries a JOIN json_each(a.path) p JOIN atlas_labels x
    ON x.project=a.project AND x.owner=a.owner AND x.node=json_extract(p.value,'$[0]')
    WHERE a.project=n.project AND a.owner=n.owner AND a.note=n.id AND a.revision=n.revision AND x.locked=1)
 AND NOT EXISTS(SELECT 1 FROM managed_refs r JOIN managed_tasks t ON t.job=r.job
    WHERE r.note=n.id AND r.revision=n.revision AND t.project=n.project AND t.owner=n.owner
    AND t.state IN ('rejected','undone'))
 AND NOT EXISTS(SELECT 1 FROM evolution_events z WHERE z.project=n.project AND z.owner=n.owner
    AND z.note=n.id AND z.revision=n.revision AND z.op='resolve' AND z.undone IS NULL)
 AND NOT EXISTS(SELECT 1 FROM evolution_edges x WHERE x.project=n.project AND x.owner=n.owner
    AND x.kind='conflict' AND ((x.source=n.id AND x.source_revision=n.revision)
    OR (x.target=n.id AND x.target_revision=n.revision)))
 AND NOT EXISTS(SELECT 1 FROM project_records p WHERE p.note=n.id AND p.revision=n.revision
    AND (json_extract(p.payload,'$.stage')='proposed' OR json_extract(p.payload,'$.branch')<>''))
 AND NOT EXISTS(SELECT 1 FROM project_briefs b WHERE b.project=n.project AND b.owner=n.owner
    AND b.topic=d.topic)
 AND (e.source<>'historical' OR EXISTS(SELECT 1 FROM automation_existing a
    WHERE a.project=n.project AND a.owner=n.owner AND a.note=n.id AND a.generation=? AND n.revision=1))
"""


def _metadata(db, store, who, requested=None):
    queue = getattr(store, "_catalog_queue", None)
    if not queue or not astra_daily.active(db, who, queue):
        return
    full = bool(daily_full.access(db, who, queue))
    sql = _META
    args = (store.encoder.key, *who, automation_policy.generation(db, who))
    if requested is not None:
        sql += " AND n.id IN (SELECT value FROM json_each(?))"
        args += (json.dumps(list(requested)),)
    else:
        sql += " ORDER BY n.updated DESC,n.id LIMIT ?"
        args += (_MAX_SCAN,)
    now = evolution._now()
    for row in db.execute(sql, args):
        if requested is not None and requested.get(row["id"]) != row["revision"]:
            continue
        if row["policy"]:
            life = evolution._timed(json.loads(row["policy"]), now)
            if (life["protected"] or life.get("hold") or life.get("manual")
                    or life["state"] in ("expired", "pending")):
                continue
        if row["source"] in ("studio", "historical"):
            if not full:
                continue
        else:
            if (not automation_policy.allows(db, who, "global_cloud", provider="astra", client=row["client"])
                    or not db.execute("""SELECT 1 FROM automation_lookup_grants WHERE project=? AND owner=?
                        AND client=?""", (*who, row["client"])).fetchone()):
                continue
            event = memory_events.lookup(db, who, row["id"], row["revision"])
            if (not memory_events.source_live(db, who, event)
                    or row["source"] == "learning" and not catalog_source.eligible(db, who, event)):
                continue
        yield row


def live(db, store, who, refs):
    """Invalidate the entire derived strategy when any bound source is lost."""
    if not refs:
        return False
    expected = dict(refs)
    return (len(expected) == len(refs)
            and sum(1 for _ in _metadata(db, store, who, expected)) == len(refs))


# Strip calendar/version suffixes before splitting, so repeated installments,
# same-batch copies and newer revisions are never independent votes.
_PERIOD = re.compile(r"(?:\d{4}[年./-]\d{1,2}[月./-]\d{1,2}日?|第[一二三四五六七八九十\d]+[期版次]|"
                     r"(?:版本|[vV])\s*\d+(?:\.\d+)*)")
_PHRASE = re.compile(r"[\u3400-\u9fffa-zA-Z0-9][\u3400-\u9fffa-zA-Z0-9 _-]*")


def _stem(text):
    return re.sub(r"[\W_]+", "", _PERIOD.sub("", ranking.normalize(text)))


def _concepts(text):
    # Reuse the owner's local vocabulary and grammatical segmenter. Extract
    # complete object names and facets only, never values, snippets or answers.
    for pattern in (brain_filing._PRODUCT, history_concepts._MATCH, atlas.TERMS):
        for match in pattern.finditer(text):
            yield match[0]
    for word in horizon_terms._segments(text):
        if horizon_terms._concept(word):
            yield word


def _questions(title, body, topic, style):
    direct = [(f"还记得之前提过{p}吗？", (p,)) for p in _PHRASE.findall(title) if 3 <= len(p) <= 36]
    # The style is fixed before scoring. Retain a direct-heading control
    # alongside shorter, reordered or conversational compound questions.
    if style == 0:
        yield from direct
    names = list(dict.fromkeys(_concepts(title)))
    if topic and topic in title:
        names.insert(0, topic + "项目" if topic + "项目" in title else topic)
    names = [n for n in names if n != title][:6]
    # Body clues are fixed domain nouns, never a named person, device,
    # literal value or a potentially identifying substring of the answer.
    facets = list(dict.fromkeys(m[0] for m in atlas.TERMS.finditer(body[:automatic.EXCERPT_LIMIT])))[:8]
    if style == 1:
        for name in names[:1]:
            yield f"还记得上次提过{name}那件事吗，当时怎么说的来着？", (name,)
    for name in names:
        for facet in facets + names:
            if facet in name or name in facet or facet == title:
                continue
            if style == 2:
                yield f"还记得当时聊到{facet}那次，{name}是怎么安排的吗？", (name, facet)
            else:
                yield f"还记得上次说过{name}的{facet}，具体是怎么回事来着？", (name, facet)
    if style:
        yield from direct


def _anchor(fields, style, corpus):
    for query, clues in _questions(*fields, style):
        if (context_plan._RESUME.search(query) or context_plan._RELEASE.search(query)
                or lookup_plan._COMPLEX.search(query) or ask_routes.requested_window(query)
                or not agent_tools._supported(ask_routes.signals(" ".join(clues)))):
            continue
        cues = tuple(map(ranking.normalize, clues))
        if sum(1 for text in corpus if all(c in text for c in cues)) == 1 and lookup_plan.safe(query):
            return query, cues


def _groups(entries):
    """Connected components keep shared projects and source copies together."""
    parent, first = {}, {}

    def root(uid):
        while uid != parent[uid]:
            parent[uid] = parent[parent[uid]]
            uid = parent[uid]
        return uid

    for uid, (_, keys, _) in entries.items():
        parent[uid] = uid
        for k in keys:
            if k[1]:
                parent[root(uid)] = root(first.setdefault(k, uid))
    groups = defaultdict(list)
    for uid in entries:
        groups[root(uid)].append(uid)
    return groups.values()


def build(db, store, who, *, exclude=(), prefer=(), seen=(), limit=_LIMIT):
    """Return disjoint local corpora. No holdout vector is ranked in training."""
    preferred, used, tried = set(prefer), set(exclude), set(seen)
    entries = {}
    with local_scan():
        rows = list(_metadata(db, store, who))
        if not rows:
            return [], []
        hints = managed_evidence.weights(db, who)
        for row in rows:
            uid = row["id"]
            if hints.get(uid, 1) <= 0:
                continue
            try:
                note = daily_sources.source(db, who, store._catalog_queue, uid, row["revision"], hints)
            except agent_tools.Obsolete:
                continue
            if (note["branch"] != "" or note["life"] in ("expired", "core")
                    or managed_evidence.has_brief(db, who, note)
                    or not evolution.reviewable(db, who, [note])
                    or not automatic.may_inject(note, note["record"])
                    or automatic._TENTATIVE.search(note["title"] + "\n" + note["body"])
                    or note["event"]["source"] == "studio" and not catalog_source.eligible(db, who, note["event"])):
                continue
            if not row["policy"] and any(evolution._window(note["title"] + "\n" + note["body"])):
                continue
            topic = note["topic"] or row["topic"] or project_discovery.extract(note)[0]
            keys = (("topic", _stem(topic)), ("title", _stem(note["title"])),
                    ("body", digest(_stem(note["body"]))), ("batch", row["batch"]))
            entries[uid] = (row, keys, tuple(map(ranking.normalize, (note["title"], note["body"], topic))))
    folds = [{}, {}]
    for members in _groups(entries):
        oldest = min(members, key=lambda k: (entries[k][0]["created"], k))
        group = digest("retrieval-group-v1/" + oldest)
        folds[int(group[0], 16) % 2][group] = members

    def select(fold, blind):
        # A held-out source cannot influence how a training question is phrased.
        corpus = ["\n".join(entries[k][2][:2]) for ids in fold.values() for k in ids]
        for group, members in fold.items():
            if blind and group in used:
                continue
            for uid in sorted(members, key=lambda k: (k not in preferred, k)):
                row, _, fields = entries[uid]
                if anchor := _anchor(fields, int(group[1], 16) % 4, corpus):
                    yield Sample((uid, row["revision"]), group, *anchor)
                    break
    with local_scan():
        train, holdout = list(select(folds[0], False)), list(select(folds[1], True))
    for fold in train, holdout:
        fold.sort(key=lambda s: (s.ref[0] not in preferred, fold is train and s.ref in tried, s.group))
        del fold[max(0, min(limit, _LIMIT)):]
    return train, holdout


class _Trial:
    """Fold-private caches, fresh evidence and injection budgets per comparison."""

    def __init__(self, db, store, who, refs):
        self.db = db
        self.encoder = store.encoder
        self.actor = dict(project=who[0], user=who[1], access="studio", private=True)
        self.refs = dict(refs)
        self.allowed = ("""n.project=? AND n.owner=? AND n.status='active' AND n.scope='private'
                 AND n.id IN (SELECT value FROM json_each(?))""", (*who, json.dumps(list(self.refs))))
        self.features = ranking.feature_cache()
        self.vectors = ranking.VectorIndex()
        self.checked = OrderedDict()

    def _rank(self, query, weight, encode, phrases):
        trace = dict(automatic=True, limit=4, semantic_weight=weight)
        gate = automatic.ContextGate(self.db, query, trace, checked=self.checked)
        allowed = gate.plan(self.allowed, self.actor, self.encoder)
        ranked = ranking.rank(
            self.db, allowed, query, encode(query), 4, self.encoder.key, self.features, self.vectors,
            trace=trace, admit=gate, semantic_weight=weight,
            probes=[(p, encode(p)) for p in phrases])
        items = []
        for _, uid, sim, keyword, _ in ranked:
            row = gate.rows.get(uid)
            if (not row or self.refs.get(uid) != row["revision"] or row["scope"] != "private"
                    or row["status"] != "active" or row["project"] != self.actor["project"]
                    or row["owner"] != self.actor["user"]):
                return trace, [], True
            items.append(dict(id=uid, similarity=round(sim, 3), keyword=keyword,
                              title=row["title"], excerpt=gate.excerpts[uid]))
        return trace, items, False

    def compare(self, query, expected, policies, cues=()):
        # The only data shared between variants are local computations from
        # this read snapshot. Embeddings never outlive the question.
        embeddings, runs = {}, {}

        def encode(text):
            if text not in embeddings:
                embeddings[text] = self.encoder.encode(text)
            return embeddings[text]

        def result(weight, phrases=()):
            key = (weight, phrases)
            if key not in runs:
                runs[key] = self._rank(query, weight, encode, phrases)
            return runs[key]

        for policy in policies:
            weight = policy["weight"]
            trace, items, unsafe = result(weight)
            flash = retrieval_paths.needs_flash(query, trace, items)
            if flash and weight != 1.:
                standard, original, invalid = result(1.)
                unsafe |= invalid
                if not retrieval_paths.needs_flash(query, standard, original):
                    items, flash = original, False
            if flash and (phrases := retrieval_paths.preflight(query, policy["flash"])):
                trace, extra, invalid = result(weight, phrases)
                unsafe |= invalid
                if retrieval_paths.sufficient(trace, extra, query=query):
                    items, flash = extra, False
                    quote = ranking.normalize(items[0]["title"] + "\n" + items[0]["excerpt"])
                    unsafe |= items[0]["id"] != expected or not all(word in quote for word in cues)
            ids = [i["id"] if all(word in ranking.normalize(i["title"] + "\n" + i["excerpt"])
                                  for word in cues) else None for i in items]
            # Unanswered cloud-bound cases have no invented final quality.
            # Only measure which target was already found before any call.
            if expected is None and items:
                unsafe = True  # An abstention control must return no item at all.
            position = ids.index(expected) + 1 if expected in ids else 5
            yield position, position == 1 and not flash, unsafe


def evaluate(db, store, who, samples, baseline, variants):
    """Replay a single fold with the actual local ranker and Flash boundary.

    No cloud calls, synthetic writes, interaction counters or user-query logs.
    One independent missing-identifier control must abstain for every policy.
    """
    n = len(samples)
    result = {name: dict(n=n, before=0, after=0, regressions=0, saved_before=0,
                         saved_after=0, unsafe=0) for name in variants}
    if not samples or not variants:
        return result
    refs = [s.ref for s in samples]
    groups = {s.group for s in samples}
    if (len(groups) != n or len({int(g[0], 16) % 2 for g in groups}) != 1
            or not live(db, store, who, refs)):
        for metrics in result.values():
            metrics["unsafe"] = n
        return result
    trial = _Trial(db, store, who, refs)
    policies = [baseline, *variants.values()]
    with local_scan():
        for sample in samples:
            before, *rest = trial.compare(sample.query, sample.ref[0], policies, sample.cues)
            for metrics, after in zip(result.values(), rest):
                metrics["before"] += before[0] == 1
                metrics["after"] += after[0] == 1
                metrics["saved_before"] += before[1]
                metrics["saved_after"] += after[1]
                metrics["regressions"] += after[0] > before[0] or before[1] and not after[1]
                metrics["unsafe"] += before[2] or after[2]
        # Reserve a code absent from all bound texts. ContextGate must reject
        # every lexical or semantic near-match, including preflight probes.
        text = "\n".join(t + "\n" + b for t, b in db.execute(
            "SELECT n.title,n.body FROM notes n WHERE " + trial.allowed[0], trial.allowed[1]))
        codes = set(ask_routes._CODE.findall(ranking.normalize(text)))
        code = next(f"qx-{i}" for i in range(10000, 10001 + len(codes)) if f"qx-{i}" not in codes)
        negative = f"之前说过{code}项目的试运行位置是哪里？"
        negative_runs = trial.compare(negative, None, policies)
        control, *rest = negative_runs
        for metrics, candidate in zip(result.values(), rest):
            if candidate[0] != 5 or candidate[2] or control[2]:
                metrics["unsafe"] = max(1, metrics["unsafe"])
    return result
