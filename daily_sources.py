"""Evidence for a separately authorised, owner-wide daily Astra read.

No grant is inferred from an old receipt. It can tell us which representation
and paragraph the owner previously saw, but not who may read it today.
"""
import json

import agent_tools
import astra_full
import automation_policy as policy
import daily_evidence
import history_document
import history_redaction
import history_review
import managed_evidence
import memory_events
from file_guard import local_context_tag
from history_review import digest


def inventory(db, who, gen):
    # Use the previous classification only to place related material together.
    # An unclassified source gets the very same opportunity to be read.
    previous = {}
    for row in db.execute("""SELECT signature,refs,result FROM astra_full_jobs
            WHERE project=? AND owner=? AND generation=? AND state='done' ORDER BY rowid""", (*who,gen)):
        fmt = ("redacted" if row["signature"].startswith(history_review.PREFIX) else
               "document" if row["signature"].startswith(astra_full.DOCUMENT) else "plain")
        for key, labels in zip(json.loads(row["refs"]),json.loads(row["result"])):
            if isinstance(labels,list) and len(labels) >= 4 and all(type(i) is int for i in labels[:4]):
                previous[tuple(key)] = (labels[0], fmt, labels[3])
    return sorted((previous.get((uid,rev),(99,"redacted",0)),uid,rev)
                  for uid,rev in db.execute("""SELECT id,revision FROM notes
                  WHERE project=? AND owner=? AND scope='private' AND status='active'""",who))


def _current(db, who, queue, event, note, hints):
    """A captured turn still needs its own live source authorisation."""
    offset = 0
    if event["source"] in ("writer","learning"):
        source = next(daily_evidence._current(db,who,queue,event,hints), None)
        if not source:
            return
        note = source[0]
        if agent_tools.restricted_metadata(*(note.get("record") or {}).values()):
            return
    elif event["source"] == "system":
        import instant_links
        offset = instant_links.approved_draft(db, who, event, note)
        if (not offset
                or managed_evidence.has_brief(db,who,note) or agent_tools.record_for(db,note)):
            return
    elif event["source"] == "studio":
        # Manual owner entries have no external installation to inherit.
        if not event["client"] or event["action"] in ("undo","draft","reject","revoke"):
            return
        if managed_evidence.has_brief(db,who,note) or agent_tools.record_for(db,note):
            return
    else:
        return
    ref = (*who,note["id"],note["revision"])
    if (hints.get(note["id"],1) <= 0 or db.execute("""
        SELECT 1 FROM agent_private WHERE project=? AND owner=? AND note=?
        UNION ALL SELECT 1 FROM catalog_exclusions WHERE project=? AND owner=? AND note=? AND revision=?
        UNION ALL SELECT 1 FROM discovery_index WHERE project=? AND owner=? AND note=? AND decision='reject'
        UNION ALL SELECT 1 FROM atlas_entries e JOIN json_each(e.path) p JOIN atlas_labels l
          ON l.project=e.project AND l.owner=e.owner AND l.node=json_extract(p.value,'$[0]')
          WHERE e.project=? AND e.owner=? AND e.note=? AND e.revision=? AND l.locked=1 LIMIT 1""",
        (*ref[:3],*ref,*ref[:3],*ref)).fetchone()):
        return
    return {"lifecycle":"current", "offset":offset} if offset else {"lifecycle":"current"}


def source(db, who, queue, uid, revision, hints):
    event = memory_events.lookup(db,who,uid,revision)
    note = event and memory_events.read(db,who,event)
    if not note:
        raise agent_tools.Obsolete
    # Same source, instruction, restriction, branch and private checks as the
    # original owner review. This caller requires the separate daily grant too.
    if event["source"] == "historical":
        context = history_review._context(db,who,queue,note,event,hints)
    else:
        context = _current(db,who,queue,event,note,hints)
    if not context:
        raise agent_tools.Obsolete
    record = agent_tools.record_for(db,note)
    branch = managed_evidence.branch(dict(note,record=record))
    seal = digest([event,note,context,branch,record])
    return dict(note,event=event,record=record,topic=(record or {}).get("topic",""),
                branch=branch,life=context["lifecycle"],seal=seal,offset=context.get("offset",0))


def prepare(note, fmt, preferred):
    if note["event"]["source"] != "historical":
        # Current content is never made sendable by a historical exception.
        # Only the previously reviewed summary is eligible for an approved
        # draft. Still check the entire original against local-only restrictions.
        body = note["body"][note.get("offset",0):]
        if not managed_evidence.cloud_safe(dict(note,body=body)) or agent_tools.local_only(note["title"]+"\n"+note["body"]):
            raise agent_tools.Obsolete
        item = dict(title=note["title"],paragraphs=[body],masked=False)
    else:
        view = {"plain":astra_full._material,"document":history_document.material,
                "redacted":history_redaction.material}[fmt]
        item, reason = view(note)
        if reason or not item:
            raise agent_tools.Obsolete
    body = item["paragraphs"]
    if not body or not any(x.strip() for x in body):
        raise agent_tools.Obsolete
    if agent_tools.local_only(item["title"]+"\n"+"".join(body)):
        raise agent_tools.Obsolete
    # The index is for cross-batch reasoning only. The body pass always uses
    # every authorised paragraph, even when it has no existing classification.
    choices = [i for i,p in enumerate(body) if p.strip()]
    choices.sort(key=lambda i:(not 8 <= len(body[i]) <= 100, i != preferred-1,
                               not 10 <= len(body[i]) <= 200, abs(42-len(body[i])),i))
    pick = next((i for i in choices if not agent_tools.local_only(item["title"]+"\n"+body[i])),None)
    return dict(title=item["title"],paragraphs=body,lifecycle=note["life"],
                masked=item["masked"],pick=pick)


def project(item, overview):
    if not overview:
        return item
    if item["pick"] is None:
        raise agent_tools.Obsolete
    return dict(item,paragraphs=[item["paragraphs"][item["pick"]]])


def seal(sources):
    marker = local_context_tag("daily-read")
    return digest([marker.hex() if marker else None,[n["seal"] for n in sources]])


def anchor(note, item, pos):
    """Only exact intact sentences can become evidence in a review card."""
    text = item["paragraphs"][pos-1].strip()
    if len(text) < 4 or len(text)>1440 or note["body"].count(text) != 1:
        return
    start = note["body"].index(text)
    return (start,start+len(text))
