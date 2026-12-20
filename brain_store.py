"""Private planning batches. The caller checks live grants and owns the transaction."""

import json
import re

SCHEMA = """
CREATE TABLE IF NOT EXISTS brain_runs(
    job TEXT PRIMARY KEY NOT NULL,
    project TEXT NOT NULL, owner TEXT NOT NULL, generation INTEGER NOT NULL,
    signature TEXT NOT NULL,
    refs TEXT NOT NULL CHECK(json_type(refs)='array'),
    base_count INTEGER NOT NULL CHECK(base_count>=0),
    step TEXT NOT NULL CHECK(step IN ('plan','extract','decide')),
    state TEXT NOT NULL CHECK(state IN ('running','queued','done','failed','stale')),
    plan TEXT NOT NULL DEFAULT '{}' CHECK(json_type(plan)='object'),
    findings TEXT NOT NULL DEFAULT '{}' CHECK(json_type(findings)='object'),
    verdict TEXT NOT NULL DEFAULT '{}' CHECK(json_type(verdict)='object'),
    reason TEXT NOT NULL DEFAULT '',
    created INTEGER NOT NULL, updated INTEGER NOT NULL, due INTEGER NOT NULL,
    UNIQUE(project,owner,generation,signature)
);
CREATE INDEX IF NOT EXISTS brain_recent ON brain_runs(project,owner,generation,updated DESC);
CREATE INDEX IF NOT EXISTS brain_due ON brain_runs(state,due);
"""

# Count actual expansions, not requests that found no eligible additional source.
_TOTALS = """
SELECT count(*), count(*) FILTER (WHERE state='done'),
       count(*) FILTER (WHERE state IN ('queued','running')),
       count(*) FILTER (WHERE state='failed'),
       count(*) FILTER (WHERE json_array_length(refs)>base_count),
       coalesce(sum(CASE WHEN state='done' THEN (
           SELECT count(*) FROM json_each(verdict,'$.decisions') d
           WHERE CASE WHEN d.type='object' THEN json_extract(d.value,'$.action')='file' END
       ) END),0)
FROM brain_runs WHERE project=? AND owner=? AND generation=?
"""
_RECENT = """
SELECT job,state,step,plan,json_array_length(refs),base_count,reason,updated
FROM brain_runs WHERE project=? AND owner=? AND generation=?
ORDER BY updated DESC,rowid DESC LIMIT 6
"""
_STEPS = """
SELECT job,provider,status,total_tokens FROM agent_ledger
WHERE project=? AND owner=? AND job IN (?,?,?) ORDER BY seq
"""


def overview(db, who, generation):
    """Summarize the generation; never return source IDs, signatures or model text."""
    scope = (*who, generation)
    runs, completed, waiting, failed, expanded, filed = db.execute(_TOTALS, scope).fetchone()
    recent = []
    for job, state, step, raw, sources, base, reason, updated in db.execute(_RECENT, scope):
        plan = json.loads(raw)
        goal, action = plan.get("goal"), plan.get("action")
        keys = {job + "-" + name: name for name in ("plan", "extract", "decide")}
        steps = [
            dict(step=keys[key], provider=provider, status=status, tokens=total)
            for key, provider, status, total in db.execute(_STEPS, (*who, *keys))
        ]
        # A missing measurement is not zero, even when another step has settled.
        tokens = None
        if steps and all(item["tokens"] is not None for item in steps):
            tokens = sum(item["tokens"] for item in steps)
        recent.append(dict(
            state=state, step=step,
            goal=goal if goal in ("project", "theme", "conflict", "evolution") else "",
            action=action if action in ("expand", "delegate", "decide", "stop") else "",
            sources=sources, added=max(0, sources - base),
            reason=reason if re.fullmatch(r"[a-z]{1,16}(?:_[a-z]{1,16}){0,3}", reason) else "",
            tokens=tokens, updated=updated, steps=steps,
        ))
    return dict(runs=runs, completed=completed, waiting=waiting, failed=failed,
                expanded=expanded, filed=filed, recent=recent)
