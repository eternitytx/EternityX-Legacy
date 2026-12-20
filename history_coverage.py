"""Read-only historical coverage. Call in the same snapshot that produced channels."""

from collections import Counter
import json

import automation_existing


_CHANNELS = ("original", "excerpt", "concepts")
_REASONS = ("scope", "excluded", "conflict", "project", "review", "restricted",
            "sensitive", "instruction", "location", "format", "insufficient")

_BRAIN = """
SELECT b.refs,b.base_count,b.state,b.step,l.job IS NOT NULL
FROM brain_runs b LEFT JOIN agent_ledger l
  ON l.project=b.project AND l.owner=b.owner AND l.job=b.job||'-plan'
  AND l.provider='astra' AND l.status='ok'
WHERE b.project=? AND b.owner=? AND b.generation=? AND b.state<>'stale'
"""
_CROSS = """
SELECT h.refs FROM horizon_jobs h JOIN agent_ledger l
  ON l.project=h.project AND l.owner=h.owner AND l.job=h.job
  AND l.provider='astra' AND l.status='ok'
WHERE h.project=? AND h.owner=? AND h.generation=? AND h.state IN ('done','watch')
"""


def _sources(raw, eligible, limit=None):
    return {(r["id"], r["revision"]) for r in json.loads(raw)[:limit]
            if isinstance(r, dict) and isinstance(r.get("id"), str)
            and type(r.get("revision")) is int and (r["id"], r["revision"]) in eligible}


def summary(db, who, generation, channels):
    """Each metric counts distinct current revisions, not calls or attempted batches."""
    approved = automation_existing.approved(db, who, generation) if channels else {}
    verified = automation_existing.verified(db, who) if approved else {}
    counts = Counter()
    authorized = 0
    eligible = set()
    for uid, (revision, code) in channels.items():
        # verified() only accepts the original formal receipt at revision one.
        valid = (type(revision) is int and revision == 1 and uid in verified
                 and verified[uid] == approved.get(uid))
        authorized += valid
        if code in _CHANNELS and valid:
            eligible.add((uid, revision))
        elif code not in _REASONS:
            code = "scope"
        counts[code] += 1

    used = {name: set() for name in ("planned", "completed", "waiting", "failed", "cross")}
    if eligible:
        scope = (*who, generation)
        for raw, base, state, step, planned in db.execute(_BRAIN, scope):
            sources = _sources(raw, eligible, base)
            if planned:
                used["planned"].update(sources)
            if state == "done" and step == "decide":
                used["completed"].update(sources)
            elif state in ("queued", "running"):
                used["waiting"].update(sources)
            elif state == "failed":
                used["failed"].update(sources)
        for (raw,) in db.execute(_CROSS, scope):
            used["cross"].update(_sources(raw, eligible))

    return dict(total=len(channels), authorized=authorized, eligible=len(eligible),
                counts={k: counts[k] for k in _REASONS if counts[k]},
                **{k: counts[k] for k in _CHANNELS},
                **{k: len(v) for k, v in used.items()})
