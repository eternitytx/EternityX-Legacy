"""Read-only receipt gate. Passing is neither text clearance nor cloud consent."""

import agent_tools
import automation_policy
import catalog_source
import evolution
import managed_evidence
import memory_events


def load(db, who, event, hints, *, isolated=False):
    """Use the caller's snapshot and current managed_evidence.weights for this owner."""
    if not isinstance(event, dict) or (event.get("project"), event.get("owner")) != who:
        return None, "scope"
    uid, rev = event.get("note"), event.get("revision")
    if (not isinstance(uid, str) or not uid or type(rev) is not int or rev != 1
            or event.get("source") != "historical" or event.get("action") != "historical"):
        return None, "scope"
    saved = memory_events.lookup(db, who, uid, rev)
    # For historical events eligible calls automation_existing.allowed, including
    # the original revision fingerprint, private exceptions and current generation.
    if saved != event or not catalog_source.eligible(db, who, saved):
        return None, "scope"

    ref = (*who, uid, rev)
    generation = automation_policy.generation(db, who)
    if hints.get(uid, 1) <= 0 or db.execute("""
        SELECT 1 FROM catalog_exclusions WHERE project=? AND owner=? AND note=? AND revision=?
        UNION ALL SELECT 1 FROM discovery_index WHERE project=? AND owner=? AND note=?
            AND decision='reject' LIMIT 1""", (*ref, *who, uid)).fetchone():
        return None, "excluded"
    if db.execute("""
        SELECT 1 FROM evolution_edges WHERE project=? AND owner=? AND kind='conflict'
            AND ((source=? AND source_revision=?) OR (target=? AND target_revision=?))
        UNION ALL SELECT 1 FROM managed_tasks t JOIN managed_refs r ON t.job=r.job
            WHERE t.project=? AND t.owner=? AND r.note=? AND r.revision=? AND t.generation=?
              AND t.state IN ('pending','queued','running') AND t.route IN ('conflict','duplicate')
        LIMIT 1""", (*ref, uid, rev, *ref, generation)).fetchone():
        return None, "conflict"

    # A processed but unclassified document can go to full-source safety review.
    # Neither a missing catalog revision nor a pending review is an empty bucket.
    entry = db.execute("""SELECT bucket FROM catalog_entries WHERE project=? AND owner=?
        AND note=? AND revision=? AND generation=? AND event=?""",
        (*ref, generation, saved["id"])).fetchone()
    if not entry or entry[0] == "review":
        return None, "review"
    note = memory_events.read(db, who, saved)
    if not note:
        return None, "scope"
    # A named branch can only be analyzed in a single-source document
    # request. An ambiguous branch, a project override or actual project
    # membership still forbids use under the general history grant.
    branch = managed_evidence.branch(note)
    if (agent_tools.record_for(db, note) is not None or branch is None or (branch and not isolated)
            or managed_evidence.has_brief(db, who, note)
            or db.execute("""SELECT 1 FROM discovery_index WHERE project=? AND owner=?
                AND note=? AND revision=? AND (decision='accept' OR decision LIKE 'accept:%')""",
                ref).fetchone()):
        return None, "project"
    note.update(event=saved, record=None, topic="", explicit=False, project_keys=[])
    if not evolution.reviewable(db, who, [note]):
        return None, "review"
    return note, ""
