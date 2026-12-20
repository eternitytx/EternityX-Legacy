"""Read-only vetoes for private filing. No destination or permission is inferred."""
import json

import agent_tools
import automation_policy
import managed_evidence as evidence
import managed_learning as managed
import project_evidence
from file_guard import local_scan


_REASONS = {
    "conflict": "与另一条记录存在未决冲突，请核对后再归库。",
    "duplicate": "与另一条记录疑似重复，请核对后再归库。",
}


def _excluded(db, who, note):
    return db.execute("""SELECT 1 FROM catalog_exclusions
        WHERE project=? AND owner=? AND note=? AND revision=?""",
        (*who, note["id"], note["revision"])).fetchone() is not None


def disposition(db, who, note, *, hints=None):
    """Use only the locator. Optional weights belong to this owner and snapshot."""
    version = automation_policy.generation(db, who)
    if not managed._active(db, who, version):
        return None
    uid, rev = note["id"], note["revision"]
    exclusions = project_evidence.has_table(db, "catalog_exclusions")
    if exclusions and _excluded(db, who, note):
        return None
    # The local pair is created independently of any model job. Never treat
    # dispatch state, an unverified response or a similarity score as a risk.
    jobs = db.execute("""SELECT t.* FROM managed_refs r JOIN managed_tasks t ON t.job=r.job
        WHERE r.note=? AND r.revision=? AND t.project=? AND t.owner=? AND t.generation=?
          AND t.provider='local' AND t.state='pending' AND t.route IN ('duplicate','conflict')
        ORDER BY t.route='conflict' DESC""", (uid, rev, *who, version))
    with local_scan():
        if hints is None:
            hints = evidence.weights(db, who)
        for job in jobs:
            try:
                pair, spans, _ = managed._inputs(db, who, None, job, hints=hints)
            except agent_tools.Obsolete:
                continue
            if (len(pair) != 2 or pair[0]["id"] == pair[1]["id"] or not evidence.whole(pair, spans)
                    or any(not evidence.cloud_safe(n) or (exclusions and _excluded(db, who, n))
                           or (n["event"]["source"] in ("writer", "learning")
                               and not evidence.learning_binding(db, who, n)) for n in pair)):
                continue
            route = job["route"]
            expected = evidence.local_findings(pair, route)
            if expected and json.loads(job["findings"]) == expected:
                return dict(bucket="review", topic="", reason=_REASONS[route])

        # An unnamed private note alone is not ambiguous.
        filing = managed.filing_disposition(db, who, uid, rev, hints=hints)
        if filing and filing["state"] == "review":
            return dict(bucket="review", topic="", reason=filing["reason"])
    return None
