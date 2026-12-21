"""Ephemeral project evidence from the owner's authorised daily read.

The caller checks the project delegation and keeps a single database snapshot.
Only the prepared title and paragraphs are source text for the model. Branch,
identity keys and seals are local bookkeeping, never model input.
"""
from collections import Counter
from hashlib import sha256
import json

import agent_tools
import automatic
import automation_policy as policy
import daily_sources
import managed_evidence
import project_evidence
import project_identity
from file_guard import local_scan
from history_review import digest


def _keys(db, who, note, item):
    # A copied event, a migrated source and a replayed body must not vote
    # twice. A migration batch itself is not evidence of a common origin.
    keys = project_identity.source_keys(note)
    event = note["event"]
    if event["source"] == "historical":
        for key, in db.execute("""SELECT key_id FROM sources WHERE note_id=?
                AND project=? AND owner=? AND scope='private' AND lane='memory'""",
                (note["id"], *who)):
            # Match the origin_id used on historical project cards.
            keys.add(("source", sha256(key.encode()).hexdigest()))
    elif event["source"] == "learning" and event["batch"]:
        keys.add(("source", event["batch"]))
    keys.add(("body", note["body"].strip()))
    keys.add(("body", "".join(item["paragraphs"]).strip()))
    return sorted(json.dumps([kind, digest(value)], separators=(",", ":")) for kind, value in keys)


@local_scan()
def collect(db, who, queue, generation, *, only=None):
    """Read all eligible paragraphs, without ranking, sampling or grouping.

    With only, count just the requested revisions still in this inventory.
    Recheck callers must also compare the returned refs with the expected set.
    """
    import daily_full

    if (not queue or (only is not None and not only) or policy.generation(db, who) != generation
            or not daily_full.access(db, who, queue)):
        return [], 0, {}
    hints = managed_evidence.weights(db, who)
    notes, excluded = [], Counter()
    scanned = 0
    for (_, fmt, pick), uid, rev in daily_sources.inventory(db, who, generation):
        if only is not None and (uid, rev) not in only:
            continue
        scanned += 1
        try:
            note = daily_sources.source(db, who, queue, uid, rev, hints)
        except agent_tools.Obsolete:
            excluded["source"] += 1
            continue
        try:
            item = daily_sources.prepare(note, fmt, pick)
        except agent_tools.Obsolete:
            excluded["material"] += 1
            continue
        keys = _keys(db, who, note, item)
        seal = digest([daily_sources.seal([note]), item["title"], item["paragraphs"], keys])
        notes.append(dict(id=uid, revision=rev, seal=seal, branch=note["branch"],
                          updated=note["updated"], title=item["title"], paragraphs=item["paragraphs"],
                          life=note["life"], keys=keys, kind=note["kind"]))
    notes.sort(key=lambda n: (n["id"], n["revision"]))
    return notes, scanned, dict(excluded)


@local_scan()
def visible(db, who, queue, refs, *, previews=None, materials=None):
    """Recheck source rights and the stricter live private project projection."""
    import daily_full

    if not refs or not queue or not daily_full.access(db, who, queue):
        return set()
    actor = dict(project=who[0], user=who[1], private=True, access="studio")
    gate, clause, args, hints = project_evidence.visible_scope(db, actor)
    # Keep the gate's full scope for competing claims outside the requested
    # set. Only the referenced current revisions need source revalidation.
    current = refs.intersection(map(tuple, db.execute(
        "SELECT n.id,n.revision FROM notes n WHERE " + clause, args)))
    if not current:
        return set()
    generation = policy.generation(db, who)
    result = set()
    for (_, fmt, pick), uid, rev in daily_sources.inventory(db, who, generation):
        if (uid, rev) not in current:
            continue
        try:
            note = daily_sources.source(db, who, queue, uid, rev, hints)
            record = note["record"] or {}
            if (note["life"] in ("expired", "core") or note["branch"] is None
                    or automatic._TENTATIVE.search(note["title"] + "\n" + note["body"])
                    or gate._disputed(note, record)):
                continue
            # A private read alone does not rule out a source-level refusal
            # to participate in model analysis. Verify the present view too.
            item = daily_sources.prepare(note, fmt, pick)
            # A private timeline can cite the approved redacted representation
            # without releasing its original into an automatic client context.
            if item["masked"] or not automatic.may_inject(note, record):
                if previews is None or note["event"]["source"] != "historical":
                    continue
                title = item["title"] or "历史依据"
                body = "\n".join(item["paragraphs"])
                if not automatic.may_inject(dict(note, title=title, body=body), record):
                    continue
                previews[uid, rev] = dict(title=title[:120], body=body[:220])
        except agent_tools.Obsolete:
            continue
        if materials is not None:
            # Share this exact authorised representation with the hierarchy pass.
            # Do not copy the raw record or discard the worker's redactions.
            materials[uid, rev] = dict(id=uid, revision=rev, title=item["title"], paragraphs=item["paragraphs"],
                                       updated=note["updated"], life=note["life"], branch=note["branch"])
        result.add((uid, rev))
    return result
