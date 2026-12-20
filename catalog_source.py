"""Read-only origin checks for the owner's local catalog, never a sharing grant."""

import automation_existing
import automation_policy as policy
import learn_cycle
import managed_evidence
import memory_events


def _learning(db, who, event, generation):
    # Check the actual installation, grant dates, source receipt and sequence
    # fence, not the human-readable client label or a current pairing alone.
    row = db.execute("""SELECT n.updated, e.op, e.status, e.action, e.applied_revision,
                              e.conflict, e.reason LIKE ? AS reviewed
        FROM learn_events e JOIN managed_capture g ON g.event=e.id AND g.generation=?
        JOIN notes n ON n.project=e.project AND n.owner=e.owner AND n.id=e.note AND n.revision=e.revision
        JOIN learn_history h ON h.project=e.project AND h.owner=e.owner AND h.event=e.id
             AND h.note=n.id AND h.revision=n.revision
        WHERE e.project=? AND e.owner=? AND e.id=? AND e.client=? AND e.origin='user'
          AND e.note=? AND e.revision=? AND h.action=? AND h.was=?
          AND e.occurred=? AND e.received=? AND e.failure=''""",
        (learn_cycle.APPROVED + "%", generation, *who, event["source_event"], event["client"],
         event["note"], event["revision"], event["action"], event["previous_revision"],
         event["occurred"], event["received"])).fetchone()
    if not row or not managed_evidence.learning_binding(db, who, dict(event=event, updated=row["updated"])):
        return False
    if event["action"] == "restore":
        return row["status"] == "restored" and 0 < row["applied_revision"] < event["revision"]
    return bool(event["action"] == row["action"] and row["action"] in ("add", "update", "merge")
                and row["status"] == learn_cycle.OUTCOMES[row["action"]]
                and row["applied_revision"] == event["revision"]
                and (row["reviewed"] or not row["conflict"]
                     and row["op"] in ("remember", "confirm", "correct", "extend")))


def eligible(db, who, event):
    """Validate a persisted event in the caller's read snapshot. No note text is fetched."""
    if not isinstance(event, dict) or (event.get("project"), event.get("owner")) != who:
        return False
    mode = policy.record(db, who)
    if (not mode or mode["mode"] not in ("local", "managed")
            or not policy.allows(db, who, "maintain")
            or event.get("generation", mode["generation"]) != mode["generation"]):
        return False
    saved = memory_events.lookup(db, who, event.get("note"), event.get("revision"))
    if not saved or any(event.get(k) != v for k, v in saved.items()):
        return False
    if db.execute("""SELECT 1 FROM managed_refs r JOIN managed_tasks t ON t.job=r.job
            WHERE t.project=? AND t.owner=? AND r.note=? AND r.revision=?
              AND t.state IN ('rejected','undone') LIMIT 1""",
            (*who, saved["note"], saved["revision"])).fetchone():
        return False
    if saved["action"] == "historical":
        return automation_existing.allowed(db, who, saved, mode["generation"])
    if saved["source"] not in ("studio", "learning") or not memory_events.current(db, who, saved):
        return False
    # As in the private archive, an edit cannot relabel an API or imported
    # record as a trusted personal origin. Studio sessions themselves expire.
    count = db.execute("""SELECT count(*) FROM memory_events WHERE project=? AND owner=?
        AND note=? AND revision BETWEEN 1 AND ? AND source=? AND client<>'' AND action<>'historical'""",
        (*who, saved["note"], saved["revision"], saved["source"])).fetchone()[0]
    if count != saved["revision"]:
        return False
    if saved["source"] == "studio":
        return saved["action"] in ("create", "edit", "confirm", "restore", "unshare")
    return _learning(db, who, saved, mode["generation"])
