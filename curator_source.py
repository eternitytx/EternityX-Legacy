"""Read-only cards for the owner's local curator. Metadata never supplies evidence."""

import re

from adapters.recall import learning
import agent_tools
import atlas
import auto_catalog
import automatic
import automation_policy
import catalog_classify
import catalog_source
import evolution
from file_guard import local_scan
import managed_archive
import managed_evidence
import memory_events


def _metadata(note):
    # Construct from an allowlist. Even inferred project names, branch and
    # dossier fields could reproduce a fragment of the quarantined body.
    title = note["title"]
    if (not title.isprintable() or len(title) > 100 or not learning.permitted_turn(title)
            or learning._DIRECT_TASK.search(title) or any(atlas._classify(title, "", {}))
            or not automatic.may_inject(dict(note, body=""), None)):
        return None
    return dict(id=note["id"], revision=note["revision"], event=note["event"], kind=note["kind"],
                title=title, body="", record=None, topic="", explicit=False, project_keys=[],
                branch="", bucket=note["kind"], metadata=True)


def _layout_only(db, who, event):
    """Prove a narrow formatting/location exception, never retry a policy refusal."""
    note = memory_events.read(db, who, event)
    if not note or agent_tools.record_for(db, note) is not None:
        return None
    raw = note["body"]
    # Only ordinary tabular spacing or a plain local directory separator.
    # Keep every word for the second security pass. No path is ever opened.
    clean = learning._norm(raw).replace("\t", " ")
    if atlas.PATH.search(clean):
        denied, location = atlas._classify(note["title"], raw, {})
        if (denied or not location or atlas.NETWORK.search(clean) or agent_tools.PERSONAL.search(clean)
                or learning._PRIVATE_PATH.search(clean) or re.search(r"[?&#%@\\~]|\.\.|/\.", clean)):
            return None
        clean = clean.replace("/", " ")
    elif "\t" not in raw:
        return None
    if (agent_tools.protected(raw) or learning.blocked(raw) or learning._opted_out(raw)
            or not managed_archive._safe_text(dict(note, body=clean), {}, historical=True)):
        return None
    note.update(event=event, record=None, topic="", explicit=False, project_keys=[])
    # Never use the exception for project routing, including unresolved tags.
    if (db.execute("SELECT 1 FROM discovery_index WHERE project=? AND owner=? AND note=?",
                   (*who, note["id"])).fetchone()
            or re.search(r"项目|分支|\b(?:project|branch)\b", note["title"] + "\n" + clean, re.I)
            or managed_evidence.branch(note) != "" or not evolution.reviewable(db, who, [note])):
        return None
    checked = dict(note, body=clean)
    if not auto_catalog._historical_label(checked) or catalog_classify.classify(checked)["bucket"] == "review":
        return None
    return _metadata(note)


def load(db, who, event, hints):
    """Recheck grants and the exact catalog revision inside the caller's snapshot."""
    if not isinstance(event, dict) or (event.get("project"), event.get("owner")) != who:
        return None
    uid, revision = event.get("note"), event.get("revision")
    if not isinstance(uid, str) or type(revision) is not int or hints.get(uid, 1) <= 0:
        return None
    # Never propagate extra caller fields into an otherwise title-only card.
    saved = memory_events.lookup(db, who, uid, revision)
    if not saved or saved != event or not catalog_source.eligible(db, who, saved):
        return None
    entry = db.execute("""SELECT bucket,topic FROM catalog_entries WHERE project=? AND owner=?
        AND note=? AND revision=? AND event=? AND generation=?
        AND NOT EXISTS (SELECT 1 FROM catalog_exclusions WHERE project=? AND owner=? AND note=? AND revision=?)""",
        (*who, uid, revision, saved["id"], automation_policy.generation(db, who), *who, uid, revision)).fetchone()
    if (not entry or entry["bucket"] == "review" or db.execute(
            """SELECT 1 FROM discovery_index WHERE project=? AND owner=? AND note=? AND revision=?
               AND decision='reject'""", (*who, uid, revision)).fetchone()):
        return None
    if db.execute("""SELECT 1 FROM evolution_edges WHERE project=? AND owner=? AND kind='conflict'
            AND ((source=? AND source_revision=?) OR (target=? AND target_revision=?))
        UNION ALL SELECT 1 FROM managed_tasks t JOIN managed_refs r ON t.job=r.job
            WHERE t.project=? AND t.owner=? AND r.note=? AND r.revision=? AND t.generation=?
              AND t.state IN ('pending','queued','running') AND t.route IN ('conflict','duplicate')
        LIMIT 1""", (*who, uid, revision, uid, revision, *who, uid, revision,
                     automation_policy.generation(db, who))).fetchone():
        return None
    with local_scan():
        label = auto_catalog.resolve(db, who, saved, hints)
        if not label:
            if saved["source"] == "historical" and not entry["bucket"]:
                return _layout_only(db, who, saved)
            return None
        if (label["bucket"], label["topic"]) != tuple(entry):
            return None
        try:
            note = managed_evidence.source(db, who, saved, hints)
        except agent_tools.Obsolete:
            return None
        if not managed_evidence.cloud_safe(note):
            if (not auto_catalog._historical_label(note) or label["bucket"] != note["kind"]
                    or catalog_classify.classify(note)["bucket"] == "review"):
                return None
            return _metadata(note)
        branch = managed_evidence.branch(note)
        if branch is None:
            return None
        return dict(id=uid, revision=revision, event=saved, kind=note["kind"], title=note["title"],
                    body=note["body"], record=note["record"], topic=label["topic"],
                    explicit=label["bucket"] == "project", project_keys=note["project_keys"],
                    branch=branch, bucket=label["bucket"], metadata=False)
