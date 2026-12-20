"""A receipt-scoped, classification-only view of historical documents.

This index stores reasons and revision locators, never prose or extracted terms.
A cached eligibility result alone is not an authorization to read or dispatch.
"""
import json

import agent_tools
import automation_policy as policy
import brain_filing
import brain_protocol
import curator_store
from file_guard import local_scan, local_context_tag
import history_access
import history_concepts
import history_coverage
import history_excerpt
import history_guard
import managed_evidence
import memory_events
import project_links

SCHEMA = """
CREATE TABLE IF NOT EXISTS history_channels(
 project TEXT NOT NULL, owner TEXT NOT NULL, generation INTEGER NOT NULL,
 note TEXT NOT NULL, revision INTEGER NOT NULL, event TEXT NOT NULL, channel TEXT NOT NULL,
 PRIMARY KEY(project,owner,note)
);
CREATE TRIGGER IF NOT EXISTS history_channels_owner AFTER DELETE ON members BEGIN
 DELETE FROM history_channels WHERE owner=OLD.user AND project=OLD.project;
END;
CREATE TRIGGER IF NOT EXISTS history_channels_revoke AFTER DELETE ON automation_existing BEGIN
 DELETE FROM history_channels WHERE project=OLD.project AND owner=OLD.owner AND note=OLD.note;
END;
"""
DERIVED = ("excerpt", "concepts")


def _provider(db, who, queue, event):
    return (policy.allows(db, who, "global_cloud", provider="astra")
            and (queue is None or policy.cloud_allowed(db, who, queue, "astra", [event])))


def _material(note):
    """Check the unabridged original, then validate the minimized representation."""
    reason = history_guard.veto(note)
    if reason:
        return None, reason
    for channel, make in (("excerpt", history_excerpt.excerpt), ("concepts", history_concepts.concepts)):
        fields = make(note)
        if not fields:
            continue
        card = dict(id=note["id"], revision=note["revision"], kind=note["kind"], bucket=note["kind"],
                    title=fields["title"], body=fields["body"], record=None, topic="", explicit=False,
                    branch="", event=note["event"], project_keys=[], metadata=False, history=channel)
        if (not brain_filing.eligible(card, {}) or not managed_evidence.cloud_safe(card)
                or agent_tools.local_only(card["title"] + "\n" + card["body"])):
            continue
        if project_links._EXCLUDE.search(project_links._text(card)):
            return None, "review"
        topics = brain_filing.topics(card)
        if not topics:
            continue
        try:
            brain_protocol.message("plan", [dict(source=1, title=card["title"], body=card["body"],
                                                  topics=topics)])
        except ValueError:
            continue
        if channel == "concepts":
            card["history_groups"] = history_concepts.groups(note["body"], fields)
        return card, channel
    return None, "insufficient"


def _check(db, who, queue, event, hints):
    note, reason = history_access.load(db, who, event, hints)
    if reason:
        return None, reason
    if not note or not _provider(db, who, queue, event):
        return None, "scope"
    return _material(note)


def current(db, who, queue, event, hints):
    """Rebuild a special input only if its registered channel still matches."""
    if event.get("source") != "historical":
        return None
    route = db.execute("""SELECT channel FROM history_channels WHERE project=? AND owner=?
        AND generation=? AND note=? AND revision=? AND event=?""",
        (*who, policy.generation(db, who), event["note"], event["revision"], event["id"])).fetchone()
    if not route or route[0] not in DERIVED:
        return None
    card, reason = _check(db, who, queue, event, hints)
    return card if reason == route[0] else None


def _classify(db, who, queue, e, hints, card):
    if card and not card["metadata"]:
        # Never use a different channel to rescue a rejected or pending model task.
        import brain_sources
        ref = dict(id=card["id"], revision=card["revision"])
        if not brain_sources.load(db, who, queue, [ref], "astra"):
            return None, "review"
        try:
            brain_protocol.message("plan", [dict(source=1, title=card["title"], body=card["body"],
                                                  topics=brain_filing.topics(card))])
        except ValueError:
            return None, "format"
        return None, "original"
    return _check(db, who, queue, e, hints)


def scan(queue, who, generation, epoch, cards):
    """Work in bounded snapshots. A changed catalog abandons all tentative results."""
    def valid(db):
        return (generation == policy.generation(db, who) and epoch == curator_store.epoch(db, who)
                and policy.allows(db, who, "global_cloud", provider="astra"))
    with queue.store.db() as db, local_scan():
        db.execute("BEGIN")
        if not valid(db):
            return cards
        tag = local_context_tag("curator")
        events = [dict(r) for r in db.execute("""SELECT e.* FROM memory_events e JOIN notes n
            ON n.project=e.project AND n.owner=e.owner AND n.id=e.note AND n.revision=e.revision
            WHERE e.project=? AND e.owner=? AND e.source='historical'
              AND n.scope='private' AND n.status='active' ORDER BY e.seq DESC""", who)]
        hints = managed_evidence.weights(db, who)
    routes, added = [], {}
    for start in range(0, len(events), 24):
        with queue.store.db() as db, local_scan():
            db.execute("BEGIN")
            if not valid(db) or local_context_tag("curator") != tag:
                return None
            for e in events[start:start+24]:
                uid = e["note"]
                card, code = _classify(db, who, queue, e, hints, cards.get(uid))
                routes.append((*who, generation, uid, e["revision"], e["id"], code))
                if card:
                    added[uid] = card
        yield
    with queue.store.db(True) as db, local_scan():
        if not valid(db) or local_context_tag("curator") != tag or queue.stop.is_set():
            return None
        db.execute("DELETE FROM history_channels WHERE project=? AND owner=?", who)
        db.executemany("INSERT INTO history_channels VALUES(?,?,?,?,?,?,?)", routes)
    return {**cards, **added}


def channels(db, who, generation):
    return {uid: (rev, code) for uid, rev, code in db.execute("""SELECT h.note,h.revision,h.channel
        FROM history_channels h JOIN notes n ON n.project=h.project AND n.owner=h.owner
          AND n.id=h.note AND n.revision=h.revision AND n.scope='private' AND n.status='active'
        WHERE h.project=? AND h.owner=? AND h.generation=?""", (*who, generation))}


def overlay(db, who, queue, cards, plans, hints):
    """Only Studio classification consumes this view. No access from answer or project paths."""
    for uid, (revision, code) in channels(db, who, policy.generation(db, who)).items():
        if code not in DERIVED or (uid in cards and not cards[uid]["metadata"]):
            continue
        event = memory_events.lookup(db, who, uid, revision)
        card = event and current(db, who, queue, event, hints)
        if not card:
            continue
        old = plans.get(uid, {})
        cards[uid] = card
        plans[uid] = dict(project=None, metadata=False, themes=old.get("themes", []),
                          paths=old.get("paths", []), supports=[], steps=["history"], model="skip")


def annotate(message, cards):
    """Model input remains anonymous. Distinguish a topic list from an assertion."""
    materials = [(i, "仅主题词" if c["history"] == "concepts" else "文档片段")
                 for i, c in enumerate(cards, 1) if c.get("history")]
    if materials:
        message["system"] += (
            "以下历史资料仅用于私人主题分类，编号及材料形式为" + json.dumps(materials, ensure_ascii=False)
            + "。只按可见概念分析领域与专题，不推断用户意图、身份、肯定或否定、项目归属、决定与事实。"
              "主题词的排列不代表原文顺序或关系。不要把这些材料认作独立的事实确认。")
        groups = [[i, c["history_groups"]] for i, c in enumerate(cards, 1) if c.get("history_groups")]
        if groups:
            message["system"] += (
                "主题词按标题第一个、正文顿号分隔词依次从第二个编号。以下为[材料编号, 同句出现的词号组]，"
                "仅辅助区分专题，不代表事实关系或项目关联。" + json.dumps(groups, separators=(",", ":")))
    return message
