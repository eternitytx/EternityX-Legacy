"""A personal daily reading licence for Recall's bound Astra only.

The existing calendar and managed worker run the same checklist over every
approved active source, followed by an index across batches. Stored manifests
contain source pointers and checksums only. No API or tool can grant itself
this capability. Standard daily scans need no changes to their consent.
"""
import json
import time

import agent_tools
import agent_models
import automation_policy as policy
import daily_prompt
import instant_links
import daily_sources as sources
import managed_evidence as evidence
import managed_learning as managed
import sota_review
from file_guard import local_scan
from history_review import digest
from memory import new_id, stamp

SCHEMA = """
CREATE TABLE IF NOT EXISTS astra_daily_access(
 project TEXT NOT NULL,owner TEXT NOT NULL,generation INTEGER NOT NULL,binding TEXT NOT NULL,
 consent TEXT NOT NULL,issued TEXT NOT NULL,PRIMARY KEY(project,owner)
);
CREATE TABLE IF NOT EXISTS astra_daily_books(
 project TEXT NOT NULL,owner TEXT NOT NULL,day TEXT NOT NULL,generation INTEGER NOT NULL,
 consent TEXT NOT NULL,scanned INTEGER NOT NULL,pages TEXT NOT NULL,
 PRIMARY KEY(project,owner,day)
);
CREATE TRIGGER IF NOT EXISTS astra_daily_revoke_access AFTER DELETE ON astra_daily_schedule BEGIN
 DELETE FROM astra_daily_access WHERE project=OLD.project AND owner=OLD.owner;
END;
CREATE TRIGGER IF NOT EXISTS astra_daily_end_access AFTER DELETE ON members BEGIN
 DELETE FROM astra_daily_access WHERE project=OLD.project AND owner=OLD.user;
 DELETE FROM astra_daily_books WHERE project=OLD.project AND owner=OLD.user;
END;
""" + sota_review.SCHEMA + instant_links.SCHEMA
ROUTES = ("daily_full","daily_map","instant_map")


def access(db,who,queue):
    import astra_daily
    row = db.execute("SELECT * FROM astra_daily_access WHERE project=? AND owner=?",who).fetchone()
    if (row and row["generation"]==policy.generation(db,who) and astra_daily.active(db,who,queue)
            and row["binding"]==astra_daily._binding(db,who,queue)):
        return row["consent"]


def authorize(db,who,queue,*,now=None):
    """Local operator after explicit owner consent, never a public setting.

    A prior pairing, one-off receipt, or newly enabled timer is insufficient.
    Start today's newly requested full read even if the former pair review ran.
    """
    import astra_daily
    if not db.in_transaction or not astra_daily.active(db,who,queue):
        raise PermissionError("需本人已开启每日整理并授权 Recall 的 Astra")
    if access(db,who,queue):
        return False
    now = int(time.time() if now is None else now)
    gen = policy.generation(db,who)
    db.execute("INSERT OR REPLACE INTO astra_daily_access VALUES(?,?,?,?,?,?)",
               (*who,gen,astra_daily._binding(db,who,queue),new_id(),stamp()))
    slot = astra_daily._slot(now,astra_daily._setting(db,who)["hour"])
    if slot.timestamp() <= now and not _book(db,who,slot.date().isoformat()):
        db.execute("UPDATE astra_daily_schedule SET due=? WHERE project=? AND owner=?",(now,*who))
    queue._daily_check = 0
    return True


def _book(db,who,day):
    return db.execute("SELECT * FROM astra_daily_books WHERE project=? AND owner=? AND day=?",(*who,day)).fetchone()


def _groups(records, overview):
    # Limits are per request. No per-day truncation or fixed sample.
    size, batch = 0,[]
    limit = 240000 if overview else 60000
    for entry in records:
        row = sources.project(entry[1],overview)
        n = len(daily_prompt._json(row).encode())+12
        if batch and (size+n>limit or not overview and len(batch)>=32):
            yield batch
            batch, size = [],0
        batch.append(entry)
        size+=n
    if batch:
        yield batch


def _binding(day, consent, page, notes, message):
    return digest(["daily-v1",day,consent,page,sources.seal(notes),message["fingerprint"]])


def _pages(records,day,consent,profile=None):
    # A single small batch already contains the global context.
    groups = list(_groups(records,False))
    for overview in (False, True):
        if overview and len(groups)<2:
            return
        batches = _groups((x for x in records if x[1]["pick"] is not None),True) if overview else groups
        for group in batches:
            notes = [x[0] for x in group]
            rows = [sources.project(x[1],overview) for x in group]
            page = dict(job=new_id(),mode=ROUTES[int(overview)],count=len(group),
                        masked=sum(r["masked"] for r in rows),selectors=[x[2] for x in group])
            if profile:
                page["review"] = profile
            message = daily_prompt.message(rows,day,overview=overview)
            yield page,notes,_binding(day,consent,page,notes,message)


def scan(queue,setting,now,slot,consent):
    """Reuse the Shanghai calendar. Never hold the writer while scanning text."""
    import astra_daily
    from datetime import timedelta
    who = setting["project"],setting["owner"]
    day = slot.date().isoformat()
    with queue.store.db() as db:
        db.execute("BEGIN")
        gen = policy.generation(db,who)
        try:
            _, profile = sota_review.selected(db,who,queue)
        except agent_tools.Obsolete:
            queue._daily_check = now + 60
            return
        original = _book(db,who,day)
        _,totals,once,_ = astra_daily._inventory(db,who,gen)
        refs = sources.inventory(db,who,gen) if not original else []
    records,plans = [],[]
    for offset in range(0,len(refs),8):
        with queue.store.db() as db, local_scan():
            db.execute("BEGIN")
            if queue.stop.is_set() or access(db,who,queue)!=consent:
                return
            hints = evidence.weights(db,who)
            for (_,fmt,pick),uid,rev in refs[offset:offset+8]:
                try:
                    n = sources.source(db,who,queue,uid,rev,hints)
                    item = sources.prepare(n,fmt,pick)
                except agent_tools.Obsolete:
                    continue
                records.append((n,item,[fmt,pick]))
        yield
    pages = _pages(records,day,consent,profile)
    while True:
        with local_scan():
            plan = next(pages,None)
        if plan is None:
            break
        plans.append(plan)
        yield
    with queue.store.db(True) as db:
        if (queue.stop.is_set() or policy.generation(db,who)!=gen or access(db,who,queue)!=consent
                or dict(astra_daily._setting(db,who))!=dict(setting)):
            return
        if sota_review.selected(db,who,queue)[1] != profile:
            return
        if not _book(db,who,day):
            pages = []
            for page,notes,binding in plans:
                event = dict(notes[-1]["event"],generation=gen,trigger="daily")
                spans = [(0,len(n["body"])) for n in notes]
                route = ("astra","organize",page["mode"])
                if managed._put(db,who,event,notes,spans,route,binding=binding,job_id=page["job"]):
                    pages.append(page)
            db.execute("INSERT INTO astra_daily_books VALUES(?,?,?,?,?,?,?)",
                       (*who,day,gen,consent,totals[1],json.dumps(pages)))
            # An earlier ordinary scan and the accompanying ledger stay intact.
            db.execute("INSERT OR IGNORE INTO astra_daily_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (*who,day,gen,now,*totals,len(records),once,0,json.dumps([p["job"] for p in pages])))
        db.execute("UPDATE astra_daily_schedule SET due=? WHERE project=? AND owner=?",
                   (int((slot+timedelta(days=1)).timestamp()),*who))
    if plans:
        queue.wake[True].set()


def summary(db,who,row):
    book = _book(db,who,row["day"])
    if not book:
        return
    pages = json.loads(book["pages"])
    count = sum(p["count"] for p in pages if p["mode"]=="daily_full")
    totals = dict(delivered=0,masked=0,blocked=max(0,book["scanned"]-count),batches=len(pages),
                  completed=0,proposals=0,overview=False)
    maps = done_maps = 0
    for p in pages:
        overview = p["mode"]=="daily_map"
        maps += int(overview)
        receipt = db.execute("""SELECT t.state,t.route,t.findings,l.status,l.model,d.returned_model,d.diagnostic
            FROM managed_tasks t JOIN agent_ledger l USING(project,owner,job,provider)
            JOIN agent_dispatch d USING(job,provider)
            WHERE t.project=? AND t.owner=? AND t.job=? AND t.generation=? AND t.provider='astra'""",
            (*who,p["job"],book["generation"])).fetchone()
        if (not receipt or receipt["state"]!="done" or receipt["route"]!=p["mode"]
                or receipt["status"]!="ok" or receipt["diagnostic"]
                or receipt["model"]!=p.get("review",{}).get("model",agent_tools.ASTRA)
                or receipt["returned_model"] not in agent_models.versions(receipt["model"])):
            continue
        totals["completed"]+=1
        totals["proposals"]+=len(json.loads(receipt["findings"]))
        if overview:
            done_maps+=1
        else:
            totals["delivered"]+=p["count"]
            totals["masked"]+=p["masked"]
    totals["overview"] = bool(pages) and (done_maps==maps if maps else len(pages)==1 and totals["completed"]==1)
    return totals,book["scanned"],[p["job"] for p in pages]


def _page(db,who,queue,row):
    if (row["provider"]!="astra" or row["trigger"]!="daily" or row["route"] not in ROUTES
            or row["task"]!="organize" or not managed._active(db,who,row["generation"])):
        raise agent_tools.Obsolete
    consent = access(db,who,queue)
    if row["route"]=="instant_map":
        item = instant_links.manifest(db,who,row,consent)
    else:
        item = db.execute("""SELECT b.day,j.value FROM astra_daily_books b,json_each(b.pages) j
                WHERE b.project=? AND b.owner=? AND b.generation=? AND b.consent=?
                AND json_extract(j.value,'$.job')=?""", (*who,row["generation"],consent,row["job"])).fetchone()
    if not consent or not item:
        raise agent_tools.Obsolete
    page = json.loads(item["value"])
    if page["mode"]!=row["route"]:
        raise agent_tools.Obsolete
    if row["state"] in ("queued","running") and page.get("review",{}) != sota_review.selected(db,who,queue)[1]:
        raise agent_tools.Obsolete
    return item["day"],consent,page


def _notes(db,who,queue,refs,hints,verified=None):
    notes = []
    for r in refs:
        # Only the read-only listing shares this map within one SQLite snapshot.
        key = ("daily-source", *who, r["note"], r["revision"])
        if verified is not None and key in verified:
            n = verified[key]
        else:
            n = sources.source(db,who,queue,r["note"],r["revision"],hints)
            if verified is not None:
                verified[key] = n
        if r["event"] != n["event"]["id"]:
            raise agent_tools.Obsolete
        notes.append(n)
    return notes


def _refs(db,job):
    return db.execute("SELECT * FROM managed_refs WHERE job=? ORDER BY position",(job,)).fetchall()


def prepare(queue,row):
    """Recreate the approved request outside the write lock. Never spool prose."""
    who = row["project"],row["owner"]
    with queue.store.db() as db,local_scan():
        db.execute("BEGIN")
        day,consent,page = _page(db,who,queue,row)
        notes = _notes(db,who,queue,_refs(db,row["job"]),evidence.weights(db,who))
        instant = row["route"]=="instant_map"
        overview = instant or row["route"]=="daily_map"
        if not notes or len(notes)!=len(page["selectors"]):
            raise agent_tools.Obsolete
        rows = [sources.project(sources.prepare(n,*s),overview) for n,s in zip(notes,page["selectors"])]
        message = daily_prompt.message(rows,day,overview=overview,instant=instant)
        if row["binding"]!=_binding(day,consent,page,notes,message):
            raise agent_tools.Obsolete
        return rows,message


def check(db,who,queue,row,prepared):
    """Bind the reservation and returned answer to the same live authority."""
    if not prepared:
        raise agent_tools.Obsolete
    day,consent,page = _page(db,who,queue,row)
    notes = _notes(db,who,queue,_refs(db,row["job"]),evidence.weights(db,who))
    rows,message = prepared
    if len(notes)!=len(rows) or row["binding"]!=_binding(day,consent,page,notes,message):
        raise agent_tools.Obsolete
    return notes,rows,message


def _child_signature(job,binding,route,notes,spans):
    return "agenda:"+job+":"+digest([binding,route,sources.seal(notes),spans])


def _task(kind):
    return {"conflict":"audit","progress":"progress"}.get(kind,"relations")


def decided(db,who,a,b):
    return db.execute("""SELECT 1 FROM managed_tasks t
        JOIN managed_refs a ON a.job=t.job JOIN managed_refs b ON b.job=t.job
        WHERE t.project=? AND t.owner=? AND a.note=? AND a.revision=? AND b.note=? AND b.revision=?
          AND (t.state IN ('pending','accepted','rejected','undone') OR t.reason='dismissed_link') LIMIT 1""",
        (*who,*agent_tools.ref(a),*agent_tools.ref(b))).fetchone()


def publish(db,who,queue,row,notes,rows,pairs):
    """One charge for the parent. Individually reversible, non-dispatching
    suggestions cite exactly two live source paragraphs, never a model quote.
    """
    import evolution
    import project_identity
    children = []
    for pair in pairs:
        slots = (pair["left"]-1,pair["right"]-1)
        if row["route"]=="instant_map" and 0 not in slots:
            continue
        a,b = selected = [notes[i] for i in slots]
        if (a["branch"] is None or a["branch"] != b["branch"] or a["id"]==b["id"]
                or a["life"] in ("expired","core") or b["life"] in ("expired","core")
                or project_identity.source_keys(a) & project_identity.source_keys(b)
                or not evolution.reviewable(db,who,selected)):
            continue
        anchors = [sources.anchor(notes[i],rows[i],pair[k]) for i,k in zip(slots,("a","b"))]
        if not all(anchors):
            continue
        kind = pair["kind"]
        route = "daily_"+kind
        if managed._declined(db,who,selected):
            continue
        # An already decided or awaiting pair never reappears as a second
        # suggestion. Revisions are part of identity; calendar days are not.
        if decided(db,who,a,b):
            continue
        relation = kind if kind in ("duplicate","conflict") else "related"
        evidence_rows = evidence._complete(relation,anchors)
        if not evidence_rows:
            continue
        child = new_id()
        signature = _child_signature(row["job"],row["binding"],route,selected,anchors)
        now = stamp()
        fp = digest(["agenda-pair",row["job"],route,slots])
        db.execute("""INSERT INTO managed_tasks(job,project,owner,generation,task,provider,route,
            trigger,fingerprint,binding,state,reason,findings,created,updated)
            VALUES(?,?,?,?,?,'astra',?,'daily',?,?,'pending',?,?,?,?)""",
            (child,*who,row["generation"],_task(kind),route,fp,signature,
             "conflict" if relation=="conflict" else "review",json.dumps(evidence_rows),now,now))
        db.executemany("INSERT INTO managed_refs VALUES(?,?,?,?,?,?,?)",
            [(child,i,n["event"]["id"],n["id"],n["revision"],*span)
             for i,(n,span) in enumerate(zip(selected,anchors))])
        children.append(child)
    managed._set(db,row["job"],"done","review" if children else "no_findings",children)


def child_inputs(db,who,queue,row,refs,hints,verified=None):
    """Existing Studio review path. A derived card can never reserve a model."""
    import evolution
    parts = row["binding"].split(":")
    if (len(parts)!=3 or parts[0]!="agenda" or row["state"] not in ("pending","accepted")
            or len(refs)!=2 or row["provider"]!="astra" or row["route"][6:] not in daily_prompt._KINDS
            or row["task"]!=_task(row["route"][6:])):
        raise agent_tools.Obsolete
    parent = db.execute("""SELECT t.* FROM managed_tasks t
        JOIN agent_ledger l USING(job,project,owner,provider) JOIN agent_dispatch d USING(job,provider)
        WHERE t.job=? AND t.project=? AND t.owner=? AND t.generation=? AND t.state='done'
          AND l.status='ok' AND l.model=d.returned_model AND d.diagnostic IS NULL""",
        (parts[1],*who,row["generation"])).fetchone()
    if not parent or row["job"] not in json.loads(parent["findings"]):
        raise agent_tools.Obsolete
    _,_,page = _page(db,who,queue,parent)
    model = page.get("review",{}).get("model",agent_tools.ASTRA)
    if not db.execute("SELECT 1 FROM agent_ledger WHERE job=? AND provider='astra' AND model=? AND project=? AND owner=?",
                      (parent["job"],model,*who)).fetchone():
        raise agent_tools.Obsolete
    notes = _notes(db,who,queue,refs,hints,verified)
    spans = [(r["start"],r["stop"]) for r in refs]
    kind = row["route"][6:]
    if (row["binding"]!=_child_signature(parent["job"],parent["binding"],row["route"],notes,spans)
            or not evolution.reviewable(db,who,notes) or managed._declined(db,who,notes)
            or json.loads(row["findings"])!=evidence._complete(kind if kind in ("duplicate","conflict")
                                                               else "related",spans)):
        raise agent_tools.Obsolete
    return notes,spans,None
