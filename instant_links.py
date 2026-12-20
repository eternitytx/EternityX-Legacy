"""Owner-enabled semantic linking on the existing incremental worker.

The same private source policy, ledger, review and revocation checks as the
nightly reader apply. A job has one focal event and never enters the day book.
"""
import json
from datetime import datetime

import agent_policy
import agent_tools
import automation_policy as policy
import daily_sources as sources
import evolution
import project_identity
import sota_review
from memory import new_id
from ranking import terms

SCHEMA = """
CREATE TABLE IF NOT EXISTS instant_link_access(
 project TEXT NOT NULL, owner TEXT NOT NULL, consent TEXT NOT NULL,
 after_seq INTEGER NOT NULL, PRIMARY KEY(project,owner));
CREATE TABLE IF NOT EXISTS instant_link_pages(
 job TEXT PRIMARY KEY, event TEXT UNIQUE NOT NULL, project TEXT NOT NULL, owner TEXT NOT NULL,
 day TEXT NOT NULL, consent TEXT NOT NULL, page TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS instant_link_off AFTER DELETE ON astra_daily_access BEGIN
 DELETE FROM instant_link_access WHERE project=OLD.project AND owner=OLD.owner;
END;
CREATE TRIGGER IF NOT EXISTS instant_link_clean AFTER DELETE ON managed_tasks BEGIN
 DELETE FROM instant_link_pages WHERE job=OLD.job;
END;
"""


def enable(db, who, queue):
    """Local owner operation only. Do not grant model access or replay history."""
    import daily_full
    consent = daily_full.access(db, who, queue)
    if not db.in_transaction or not consent or not sota_review.auto_enabled(db, who):
        raise PermissionError("请先核验全库授权和 SOTA 自动关联")
    sota_review.selected(db, who, queue)
    db.execute("""INSERT INTO instant_link_access SELECT ?,?,?,coalesce(max(seq),0)
        FROM memory_events WHERE project=? AND owner=?
        ON CONFLICT(project,owner) DO UPDATE SET consent=excluded.consent,after_seq=excluded.after_seq
        WHERE consent<>excluded.consent""", (*who, consent, *who))


def enabled(db, who, seq):
    return bool(db.execute("""SELECT 1 FROM instant_link_access a
        JOIN astra_daily_access d USING(project,owner,consent)
        WHERE a.project=? AND a.owner=? AND a.after_seq<?""", (*who, seq)).fetchone())


def approved_draft(db, who, event, note):
    """An internal save is not an owner session. Require the exact approval,
    original paired Codex writer, its current permission and an intact receipt.
    """
    import draft_review
    if ((event["action"], note["revision"]) not in (("confirm",2), ("restore",3)) or
            not enabled(db, who, event["seq"])):
        return False
    row = db.execute("""SELECT c.proof,e.client,e.seq FROM draft_checks c
        JOIN memory_events e ON e.note=c.note AND e.project=c.project AND e.owner=c.owner
        JOIN agent_ledger l ON l.job=c.job AND l.project=c.project AND l.owner=c.owner
        JOIN agent_dispatch d ON d.job=c.job AND d.provider=l.provider
        JOIN clients k ON k.id=e.client AND k.project=e.project AND k.user=e.owner
        JOIN learn_clients s ON s.client=e.client AND s.project=e.project AND s.owner=e.owner
        WHERE c.project=? AND c.owner=? AND c.note=? AND c.token=? AND c.state='approved'
          AND e.revision=1 AND e.status='draft' AND e.source='writer' AND e.scope='private'
          AND k.access='write' AND k.private=1 AND (k.expires=0 OR k.expires>strftime('%s','now'))
          AND s.channel='codex' AND l.provider='astra' AND l.status='ok' AND l.model=c.model
          AND d.returned_model=l.model AND d.diagnostic IS NULL
          AND NOT EXISTS(SELECT 1 FROM memory_revoked WHERE client=e.client)
          AND NOT EXISTS(SELECT 1 FROM memory_learning_fence WHERE client=e.client AND max_seq>=e.seq)
        """, (*who, note["id"], draft_review.token(db, who))).fetchone()
    if not row or not policy.allows(db, who, "global_cloud", client=row["client"], provider="astra"):
        return
    proof = json.loads(row["proof"])
    prefix = proof["date"] + "，Codex 项目需求「" + note["title"] + "」。"
    if (note["revision"] != 2 + int(bool(proof.get("archive")))
            or proof["id"] != note["id"] or draft_review.fingerprint(note) != proof["digest"]
            or not note["body"].startswith(prefix) or not proof["supported"]):
        return
    if proof["topic"] and db.execute(
        "SELECT 1 FROM project_briefs WHERE project=? AND owner=? AND topic=? COLLATE NOCASE",
        (*who, proof["topic"]),
    ).fetchone():
        return
    return len(prefix)


def candidates(db, store, who, event, focus, hints):
    """Local shortlist only. Original and reverse versions of one pair compete once."""
    import curator_search
    import numpy as np
    rows = db.execute("""SELECT n.id,n.revision,n.title,substr(n.body,1,480) AS excerpt
        FROM notes n JOIN memory_events e ON e.note=n.id AND e.revision=n.revision
        WHERE n.project=? AND n.owner=? AND n.status='active' AND n.scope='private'
        AND (e.seq<=? OR e.action='historical') ORDER BY e.seq DESC""", (*who, event["seq"]))
    cards = {r["id"]:dict(r,metadata=False) for r in rows if hints.get(r["id"], 1)>0}
    uid = focus["id"]
    if uid not in cards:
        return []
    vectors = curator_search._vectors(db, store, cards)
    def words(row):
        return terms(row["title"]+" "+row["excerpt"])
    query = words(cards[uid])
    ranked = []
    for key, card in cards.items():
        if key == uid:
            continue
        other = words(card)
        common = query & other
        lexical = len(common) / max(1, len(query)*len(other))**.5
        semantic = 0
        if key in vectors and uid in vectors:
            semantic = float(np.max(np.sum(vectors[uid]*vectors[key], axis=1)))
        if semantic >= .54 or len(common)>=2 or any(len(t)>=4 for t in common):
            ranked.append((.65*semantic+.35*lexical, key))
    return [key for _,key in sorted(ranked,reverse=True)[:24]]


def plan(db, queue, who, event, hints):
    import daily_full
    import daily_prompt
    if (event["trigger"]!="incremental" or event["action"] not in
            ("create","edit","confirm","approve","add","update","merge")
            or not enabled(db, who, event["seq"]) or not sota_review.auto_enabled(db, who)):
        return
    consent = daily_full.access(db, who, queue)
    if not consent or db.execute("SELECT 1 FROM instant_link_pages WHERE event=?", (event["id"],)).fetchone():
        return
    _, profile = sota_review.selected(db, who, queue)
    inventory = {uid:(rev,fmt,pick) for (_,fmt,pick),uid,rev in
                 sources.inventory(db, who, event["generation"])}
    def entry(uid):
        rev,fmt,pick = inventory[uid]
        note = sources.source(db, who, queue, uid, rev, hints)
        if note["branch"] is None or note["life"] in ("core","expired") or not evolution.reviewable(db, who, [note]):
            raise agent_tools.Obsolete
        row = sources.project(sources.prepare(note,fmt,pick),True)
        if not sources.anchor(note,row,1):
            raise agent_tools.Obsolete
        return note,row,[fmt,pick]
    focus,first,selector = entry(event["note"])
    if focus["event"]["id"] != event["id"]:
        return
    notes,rows,selectors = [focus],[first],[selector]
    for uid in candidates(db, queue.store, who, event, focus, hints):
        try:
            peer,row,sel = entry(uid)
        except agent_tools.Obsolete:
            continue
        if (peer["branch"]!=focus["branch"] or project_identity.source_keys(focus) & project_identity.source_keys(peer)
            or uid in json.loads(focus["related"]) or focus["id"] in json.loads(peer["related"])
            or not evolution.reviewable(db,who,[focus,peer])
            or daily_full.decided(db,who,focus,peer)):
            continue
        notes.append(peer)
        rows.append(row)
        selectors.append(sel)
        if len(notes)==7:
            break
    if len(notes)<2:
        return
    day = datetime.now(agent_policy.SHANGHAI).date().isoformat()
    page = dict(job=new_id(),mode="instant_map",count=len(notes),selectors=selectors,review=profile)
    message = daily_prompt.message(rows,day,overview=True,instant=True)
    return consent,day,page,notes,daily_full._binding(day,consent,page,notes,message)


def enqueue(db, queue, who, event, plan):
    import daily_full
    import managed_learning
    consent,day,page,notes,binding = plan
    if (not enabled(db,who,event["seq"]) or not sota_review.auto_enabled(db,who)
            or daily_full.access(db,who,queue)!=consent or sota_review.selected(db,who,queue)[1]!=page["review"]
            or db.execute("SELECT 1 FROM instant_link_pages WHERE event=?",(event["id"],)).fetchone()):
        return set()
    spans = [(0,len(n["body"])) for n in notes]
    if not managed_learning._put(db,who,dict(event,trigger="daily"),notes,spans,
                                 ("astra","organize","instant_map"),binding=binding,job_id=page["job"]):
        return set()
    db.execute("INSERT INTO instant_link_pages VALUES(?,?,?,?,?,?,?)",
               (page["job"],event["id"],*who,day,consent,json.dumps(page)))
    return {n["id"] for n in notes}


def manifest(db, who, row, consent):
    item = db.execute("""SELECT p.day,p.page AS value,e.seq FROM instant_link_pages p
        JOIN memory_events e ON e.id=p.event AND e.project=p.project AND e.owner=p.owner
        JOIN managed_refs r ON r.job=p.job AND r.event=p.event AND r.position=0
        WHERE p.project=? AND p.owner=? AND p.job=? AND p.consent=?""",
        (*who,row["job"],consent)).fetchone()
    if (not item or not enabled(db,who,item["seq"]) or
            row["state"] in ("queued","running") and not sota_review.auto_enabled(db,who)):
        raise agent_tools.Obsolete
    return item
