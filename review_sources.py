"""Ephemeral evidence for delegated review. Each source keeps its own live grant."""
import json

import agent_tools
import automation_policy
import daily_evidence
import draft_review
import learn_store
import managed_evidence
import memory_events
import private_review_apply
import review_evidence
from adapters.recall import draft_context
from ranking import normalize
from review_tools import _probes


def peers(db, who, source, proof):
    """Require a previously attested, still approved, immutable peer of this writer."""
    import private_review
    if not proof.get("topic") or proof.get("evidence") != "verified":
        return
    origin = memory_events.lookup(db, who, source["id"], 1)
    branch = learn_store.branch_of(source)
    if not origin or branch is None:
        return
    rows = db.execute("""SELECT n.*,d.proof FROM draft_checks d JOIN notes n ON n.id=d.note
        AND n.owner=d.owner AND n.project=d.project
        WHERE d.project=? AND d.owner=? AND d.state='approved' AND n.id<>?
        AND n.scope='private' AND n.status='active' AND n.related='[]'
        AND json_valid(d.proof) AND json_extract(d.proof,'$.workspace')=?
        AND json_extract(d.proof,'$.topic')=? ORDER BY n.updated DESC,n.id LIMIT 20""",
        (*who, source["id"], proof["workspace"], proof["topic"]))
    for r in rows:
        old = json.loads(r["proof"])
        if (not old.get("supported") or old.get("id") != r["id"] or old.get("event") != r["idem"]
                or old.get("digest") != draft_review.fingerprint(r)
                or learn_store.branch_of(r) != branch or not review_evidence.summary_safe(r)
                or r["revision"] != 1 + old.get("archive", 1)):
            continue
        receipt = private_review._reviewed_source(db, who, r["id"], "approved")
        if not receipt or receipt["client"] != origin["client"]:
            continue
        try:
            target, meta = private_review_apply._target(db, who, source, None, r["id"], r["revision"], "duplicate")
            if meta or not review_evidence._project_allowed(db, who, target, old["topic"], (), False):
                continue
        except (ValueError, PermissionError):
            continue
        yield target, old


def requested(db, who, queue, wanted, seeds):
    """Only the private receipt operator can ask for candidates. Never return texts."""
    import review_journal
    if not wanted or not draft_review.delegated(db, who, queue):
        return []
    allowed = set()
    for seed in seeds:
        if not draft_review.valid_receipt(seed) or seed["id"] not in wanted:
            continue
        job = review_journal.last(db, who, seed["id"])
        if job and job["revision"] > 1:
            key = "continuation" if review_journal.partial(db, who, seed["id"], job["revision"]) else "archive"
            seed = dict(seed, **{key:job["revision"]})
        source = draft_review.current(db, who, seed)
        if source:
            allowed.update(n["id"] for n, _ in peers(db, who, source, seed))
    return sorted(allowed)[:16]


def validate_peer(db, who, note, old, turns):
    """Legacy source hashes can prove pristine text, never an unbound projection."""
    if not isinstance(turns, list) or not turns or any(not isinstance(t, dict) for t in turns):
        return False
    if old.get("context_hash"):
        receipt = old
    else:
        if "matched" not in old or any("isolated_hash" in t or "question" in t for t in turns):
            return False
        receipt = dict(old, evidence="verified", context_hash=draft_context.seal(turns))
    return (draft_context.validate(receipt, turns, delegated=True)
            and all(review_evidence._safe_field(t["text"]) and
                    ("question" not in t or review_evidence._safe_field(t["question"]+" "+t["text"]))
                    for t in turns)
            and review_evidence._project_allowed(db, who, note, old["topic"], turns, False))


def records(db, who, queue, source, proof):
    """Reuse daily standing permissions. Never consume one-off history grants or model summaries."""
    topic = normalize(proof["topic"])
    branch = learn_store.branch_of(source)
    if not topic or branch is None:
        return
    hints = managed_evidence.weights(db, who)
    verified = {}
    rows = db.execute("""SELECT n.id,n.revision,e.source FROM notes n JOIN memory_events e
        ON e.note=n.id AND e.revision=n.revision AND e.project=n.project AND e.owner=n.owner
        LEFT JOIN project_records p ON p.note=n.id AND p.revision=n.revision
        LEFT JOIN discovery_index i ON i.note=n.id AND i.revision=n.revision AND i.project=n.project AND i.owner=n.owner
        WHERE n.project=? AND n.owner=? AND n.id<>? AND n.status='active' AND n.scope='private'
        AND e.source IN ('writer','learning','historical')
        AND (json_extract(p.payload,'$.topic')=? OR i.topic=?) ORDER BY n.updated DESC,n.id LIMIT 24""",
        (*who, source["id"], proof["topic"], proof["topic"]))
    for uid, rev, kind in rows:
        if kind == "historical":
            item = db.execute("""SELECT j.* FROM astra_full_jobs j,json_each(j.refs) r
                WHERE j.project=? AND j.owner=? AND j.generation=? AND j.state='done'
                AND json_extract(r.value,'$[0]')=? AND json_extract(r.value,'$[1]')=? ORDER BY j.rowid DESC LIMIT 1""",
                (*who, automation_policy.generation(db, who), uid, rev)).fetchone()
        else:
            item = memory_events.lookup(db, who, uid, rev)
        if not item:
            continue
        try:
            for card, full in daily_evidence.entries(db, who, queue, item, hints, verified):
                if (card["id"] == uid and card["revision"] == rev and card["branch"] == branch
                        and card["topic"] == topic and card["project_keys"] == [topic]
                        and not managed_evidence.has_brief(db, who, full) and review_evidence.safe(card)):
                    yield card
        except (agent_tools.Obsolete, PermissionError, ValueError):
            continue


def expand(db, who, queue, source, proof, query, data, message, limit, *, history_refs=()):
    """Read-only project references cannot be selected as mutation targets."""
    if not proof["topic"]:
        return []
    keys = _probes(query)
    context = _probes(source["title"] + " " + source["body"]) - _probes(proof["topic"])
    def rank(text):
        tokens = _probes(text)
        return (len(tokens & keys), len(tokens & context))

    candidates, indexed = [], []
    pool = getattr(queue, "review_support", {})
    for note, old in peers(db, who, source, proof):
        if db.execute("""SELECT 1 FROM discovery_index WHERE project=? AND owner=? AND note=?
                AND revision=? AND topic=? AND decision<>'reject' AND (strength=3 OR decision='accept')""",
                (*who, note["id"], note["revision"], proof["topic"])).fetchone():
            import private_review
            try:
                summary = (private_review._legacy_summary(db, who, queue, note, old)
                           if "matched" in old else note["body"] if old.get("evidence") == "verified" else "")
                if summary and review_evidence.safe(dict(title=note["title"], body=summary)):
                    event = memory_events.lookup(db, who, note["id"], note["revision"])
                    indexed.append(dict(note, body=summary, event=event, kind="indexed_memory"))
            except (agent_tools.Obsolete, ValueError, PermissionError):
                pass
        turns = pool.get(note["id"])
        if not validate_peer(db, who, note, old, turns):
            continue
        score = max(rank(t["text"]) for t in turns)
        if score[0] or score[1] >= 2:
            candidates.append((score, note, old, turns))
    result = []
    bindings = message.setdefault("review_bindings", {})
    users = data["user_context"]
    size = sum(len(t[k].encode()) for t in users for k in ("user", "assistant_question") if k in t)
    known = {t["user"] for t in users}
    for _, note, old, turns in sorted(candidates, key=lambda x:x[0], reverse=True)[:2]:
        added = [t for t in turns if t["text"] not in known]
        cost = sum(len(t[k].encode()) for t in added for k in ("text","question") if k in t)
        if len(users)+len(added)>64 or size+cost>draft_context.MAX_EVIDENCE_BYTES:
            continue
        size += cost
        sessions = {}
        for t in added:
            ref = f"U{len(users)+1}"
            entry = dict(ref=ref, user=t["text"], at=t["at"], source="verified_peer",
                         conversation=sessions.setdefault(t["thread"], len(users)+1))
            if "isolated_hash" in t:
                entry["isolated"] = True
            if "question" in t:
                entry["assistant_question"] = t["question"]
            users.append(entry)
            known.add(t["text"])
            bindings[ref] = (note["id"], note["revision"], old["sources"], draft_context.seal(turns), t["key"])
            result.append(ref)
    data["verified_messages"] = len(users)
    archive = data.setdefault("project_records", [])
    used = sum(len(r["text"]) for r in data["history"] + archive)
    cards = [*records(db, who, queue, source, proof), *indexed]
    for card in sorted(cards, key=lambda c:rank(c["body"]), reverse=True):
        if (card["id"], card["revision"]) in history_refs:
            continue
        score = rank(card["body"])
        if not score[0] and score[1] < 2:
            continue
        if len(archive) >= 4 or used + len(card["body"]) > limit or any(r["text"] == card["body"] for r in archive + data["history"]):
            continue
        label = f"P{len(archive)+1}"
        archive.append(dict(ref=label, title=card["title"], text=card["body"], kind=card["kind"]))
        bindings[label] = (card["id"], card["revision"], card["event"]["id"])
        result.append(label)
        used += len(card["body"])
    return result
