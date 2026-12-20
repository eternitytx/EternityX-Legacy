"""One owner-scoped local event consumer and one bounded model step per queue pass.

Store/Queue own startup and transactions. No thread, token, browser session,
memory write or provider is created here. A task stores references, not prose.
"""

import json
import logging
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS managed_support(
    event TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL,
    note TEXT NOT NULL, revision INTEGER NOT NULL, binding TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS managed_support_note ON managed_support(project,owner,note,revision);
CREATE TRIGGER IF NOT EXISTS managed_support_removed AFTER DELETE ON members BEGIN
    DELETE FROM managed_support WHERE project=OLD.project AND owner=OLD.user;
END;
CREATE TRIGGER IF NOT EXISTS managed_support_forget AFTER DELETE ON learn_events BEGIN
    DELETE FROM managed_support WHERE event=OLD.id;
END;
CREATE TABLE IF NOT EXISTS managed_cadence(
    project TEXT NOT NULL, owner TEXT NOT NULL, review_days INTEGER NOT NULL,
    conflict_days INTEGER NOT NULL, PRIMARY KEY(project,owner),
    CHECK(conflict_days BETWEEN 1 AND review_days AND review_days<=90)
);
CREATE TRIGGER IF NOT EXISTS managed_cadence_removed AFTER DELETE ON members BEGIN
    DELETE FROM managed_cadence WHERE project=OLD.project AND owner=OLD.user;
END;
CREATE TABLE IF NOT EXISTS managed_tasks(
    job TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL, generation INTEGER NOT NULL,
    task TEXT NOT NULL, provider TEXT NOT NULL, route TEXT NOT NULL, trigger TEXT NOT NULL,
    fingerprint TEXT NOT NULL, binding TEXT NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL,
    findings TEXT NOT NULL DEFAULT '[]', created TEXT NOT NULL, updated TEXT NOT NULL,
    wait_ms INTEGER, due INTEGER NOT NULL DEFAULT 0,
    UNIQUE(project,owner,generation,fingerprint)
);
CREATE INDEX IF NOT EXISTS managed_queue ON managed_tasks(state,due,created);
CREATE INDEX IF NOT EXISTS managed_owner ON managed_tasks(project,owner,updated);
CREATE INDEX IF NOT EXISTS managed_replay ON managed_tasks(project,owner,fingerprint);
CREATE TABLE IF NOT EXISTS managed_refs(
    job TEXT NOT NULL, position INTEGER NOT NULL, event TEXT NOT NULL, note TEXT NOT NULL,
    revision INTEGER NOT NULL, start INTEGER NOT NULL, stop INTEGER NOT NULL,
    PRIMARY KEY(job,position)
);
CREATE INDEX IF NOT EXISTS managed_by_note ON managed_refs(note,revision);
CREATE TRIGGER IF NOT EXISTS managed_removed AFTER DELETE ON managed_tasks BEGIN
    DELETE FROM managed_refs WHERE job=OLD.job;
END;
CREATE TRIGGER IF NOT EXISTS managed_forget AFTER DELETE ON members BEGIN
    DELETE FROM managed_tasks WHERE project=OLD.project AND owner=OLD.user;
END;
""" + "".join(
    f"""
CREATE TRIGGER IF NOT EXISTS managed_invalidate_{op} AFTER {op} ON notes BEGIN
    UPDATE managed_tasks SET state='stale',reason='source_changed',findings='[]',
        updated=strftime('%Y-%m-%dT%H:%M:%f+00:00','now')
        WHERE job IN (SELECT job FROM managed_refs WHERE note={row}.id AND ({test}))
          AND state IN ('queued','running','pending','accepted');
END;
"""
    for op, row, test in (
        ("INSERT", "NEW", "revision<>NEW.revision OR NEW.scope<>'private' OR NEW.status<>'active'"),
        ("UPDATE", "NEW", "revision<>NEW.revision OR NEW.scope<>'private' OR NEW.status<>'active'"),
        ("DELETE", "OLD", "1"),
    )
)

LOG = logging.getLogger("recall.managed")
STATES = ("queued", "running", "pending", "accepted", "rejected", "undone",
          "done", "failed", "unknown", "stale", "cancelled")


def recover(db):
    """A committed reservation might already have been billed."""
    return db.execute("""UPDATE managed_tasks SET state='unknown',reason='interrupted',
        updated=strftime('%Y-%m-%dT%H:%M:%f+00:00','now') WHERE state='running'""").rowcount


def cancel(db, who):
    """Invalidate this generation only. The ledger settles independently."""
    return db.execute("""UPDATE managed_tasks SET state='cancelled',reason='policy',findings='[]',
        updated=strftime('%Y-%m-%dT%H:%M:%f+00:00','now')
        WHERE project=? AND owner=? AND state IN ('queued','running','pending','accepted')""", who).rowcount


def _active(db, who, generation):
    import automation_policy as policy

    return (policy.mode(db, who) in ("managed", "local")
            and generation == policy.generation(db, who)
            and policy.allows(db, who, "maintain"))


def cadence(db, who):
    row = db.execute("""SELECT review_days,conflict_days FROM managed_cadence
        WHERE project=? AND owner=?""", who).fetchone()
    return dict(row) if row else dict(review_days=7, conflict_days=1)


def set_cadence(db, who, *, review_days, conflict_days):
    """Owner Studio endpoint holds the write transaction. No change of grants."""
    import automation_policy as policy

    if not db.in_transaction or not db.execute(
            "SELECT 1 FROM members WHERE project=? AND user=?", who).fetchone():
        raise PermissionError("需本人空间的写事务")
    if (type(review_days) is not int or type(conflict_days) is not int
            or not 1 <= conflict_days <= review_days <= 90):
        raise ValueError("复核周期须为 1 至 90 个整天，冲突周期不能长于普通周期")
    old = cadence(db, who)
    new = dict(review_days=review_days, conflict_days=conflict_days)
    if old == new:
        return new
    db.execute("INSERT OR REPLACE INTO managed_cadence VALUES(?,?,?,?)",
               (*who, review_days, conflict_days))
    # Move the next deadline relative to the last check. An already overdue
    # item stays due. Never touch retries, model jobs or reservations.
    db.execute("""UPDATE memory_work AS w SET due=max(1,due + CASE WHEN EXISTS (
        SELECT 1 FROM managed_refs r JOIN managed_tasks t ON t.job=r.job
        WHERE r.event=w.event AND t.generation=w.generation AND t.provider='local'
          AND t.route='conflict' AND t.state='pending')
        THEN ? ELSE ? END)
        WHERE project=? AND owner=? AND generation=? AND state='done' AND due>?""",
        ((conflict_days-old["conflict_days"])*86400, (review_days-old["review_days"])*86400,
         *who, policy.generation(db, who), int(time.time())))
    return new


def _filing(db, who, note_id, revision, hints):
    """Hints belong to this owner and read snapshot only. Never cache a grant."""
    import agent_tools
    import automation_policy
    import evolution
    import managed_evidence as evidence
    import memory_events
    import re
    from ranking import normalize
    from file_guard import local_scan

    if not _active(db, who, automation_policy.generation(db, who)):
        return None, None
    event = memory_events.lookup(db, who, note_id, revision)
    if not event or event["action"] == "historical" or event["source"] not in ("writer", "learning"):
        return None, None
    with local_scan():
        try:
            if hints is None:
                hints = evidence.weights(db, who)
            note = evidence.source(db, who, event, hints)
        except agent_tools.Obsolete:
            return None, None
        if not evolution.reviewable(db, who, [note]) or not evidence.cloud_safe(note):
            return None, None
        # Discovery reads only a prefix. Check the full text for unresolved
        # project references. A weak label alone cannot select a destination.
        topic = note["topic"]
        fields = (note["title"], note["body"], (note.get("record") or {}).get("evidence", ""))
        explicit = topic and note["explicit"] and len(note["project_keys"]) == 1
        subject = "" if explicit else evidence.filing_subject(note)
        if subject:
            topic, explicit = subject, True
        unresolved = bool(explicit and evidence.ambiguous_subject(topic))
        for field in fields:
            text = normalize(field)
            if explicit:
                # A longer name ending in the same characters is a different
                # project. Only consume a complete named subject or label.
                text = re.sub(r"(?:^(?:我确认|记住:|关于|继续|更正:)?|(?<![\w.-]))"
                              + re.escape(topic) + "项目", "", text)
                text = re.sub(r"项目:" + re.escape(topic) + r"(?![\w.-])", "", text)
            if "项目" in text:
                unresolved = True
        if not explicit or unresolved:
            if not evidence.learning_binding(db, who, note):
                return None, None
            if unresolved or len(note["project_keys"]) > 1:
                return None, dict(state="review", reason="项目归属不明确，请核对后再归库。")
            return None, dict(state="private", reason="没有明确的项目依据，保留在本人原库。")
        if subject:
            # D12 identifies a filing scope only, never a milestone.
            branch, stage = evidence.branch(note), "unknown"
            if branch is None or not evidence.learning_binding(db, who, note):
                return None, None
        else:
            cue = evidence.handoff(db, who, note)
            if not cue:
                return None, None
            _, branch, stage = cue
        return dict(note=note_id, revision=revision, event=event["id"], source=event["source"],
                    source_event=event["source_event"], topic=topic, branch=branch, stage=stage), None


def filing_candidate(db, who, note_id, revision, *, hints=None):
    """A live source locator only. Never implies a destination or a grant."""
    return _filing(db, who, note_id, revision, hints)[0]


def filing_disposition(db, who, note_id, revision, *, hints=None):
    """Explain only eligible sources for which no unique candidate was found."""
    return _filing(db, who, note_id, revision, hints)[1]


def _support_source(db, who, note_id, revision):
    import agent_tools
    import automation_policy as policy
    import evolution
    import managed_evidence as evidence
    import memory_events

    event = memory_events.lookup(db, who, note_id, revision)
    if (not event or event["action"] == "historical" or not memory_events.source_live(db, who, event)
            or not _active(db, who, policy.generation(db, who))):
        return None
    try:
        note = evidence.source(db, who, event, evidence.weights(db, who))
    except agent_tools.Obsolete:
        return None
    if not evolution.reviewable(db, who, [note]) or not evidence.cloud_safe(note):
        return None
    return evidence.learning_binding(db, who, note)


def link_support(db, who, item, note_id, revision):
    """Called by the verified local worker just before scrubbing the duplicate."""
    import automation_policy as policy
    from memory import digest

    source = _support_source(db, who, note_id, revision)
    paired = policy.paired(db, who, item["client"])
    if source and paired:
        db.execute("""INSERT OR IGNORE INTO managed_support VALUES(?,?,?,?,?,?)""",
                   (item["id"], *who, note_id, revision, digest(source + paired)))


def supports(db, who, note_id, revision):
    """Additional receipts only. They neither grant read access nor add votes."""
    import automation_policy as policy
    import learn_worker
    from memory import digest
    from file_guard import local_scan

    rows = db.execute("""SELECT e.*,s.binding FROM managed_support s JOIN learn_events e
        ON e.id=s.event AND e.project=s.project AND e.owner=s.owner
        WHERE s.project=? AND s.owner=? AND s.note=? AND s.revision=?
        AND e.origin='user' AND e.op IN ('confirm','remember') AND e.status='ignored'
        ORDER BY e.occurred DESC,e.rowid DESC""", (*who, note_id, revision))
    receipts = []
    with local_scan():
        source = None
        for row in rows:
            if source is None:
                source = _support_source(db, who, note_id, revision)
                if not source:
                    return []
            paired = policy.paired(db, who, row["client"])
            if (paired and digest(source + paired) == row["binding"]
                    and learn_worker._valid(db, row)):
                receipts.append(dict(event=row["id"], channel=row["channel"], occurred=row["occurred"]))
    return receipts


def _set(db, job, state, reason, findings=()):
    from memory import stamp

    db.execute("""UPDATE managed_tasks SET state=?,reason=?,findings=?,updated=? WHERE job=?""",
               (state, reason, json.dumps(list(findings)), stamp(), job))


def _literal_pair(notes):
    import managed_evidence

    return (managed_evidence.explicit_relation(notes)
            or any(a["id"] in json.loads(b.get("related") or "[]") for a, b in (notes, notes[::-1])))


def _strong_pair(db, who, notes):
    """Similarity alone is a private discovery hint, not an inbox obligation."""
    for note in notes:
        if note.get("record"):
            return True
        if db.execute("""SELECT 1 FROM discovery_index WHERE project=? AND owner=?
                AND note=? AND revision=? AND strength=3 AND topic<>'' AND decision<>'reject'""",
                (*who, note["id"], note["revision"])).fetchone():
            return True
    return _literal_pair(notes)


def _siblings(db, who, notes):
    """Same exact evidence set in either order, across model goals and modes."""
    first = notes[0]
    jobs = db.execute("""SELECT t.job,t.state,r.event FROM managed_tasks t
        JOIN managed_refs r ON r.job=t.job
        WHERE t.project=? AND t.owner=? AND t.route<>'handoff'
          AND t.state IN ('queued','pending','running','rejected','undone')
          AND t.job IN (SELECT job FROM managed_refs WHERE note=? AND revision=?)""",
        (*who, first["id"], first["revision"]))
    groups = {}
    for job, state, event in jobs:
        groups.setdefault((job, state), set()).add(event)
    keys = {n["event"]["id"] for n in notes}
    return [key for key, refs in groups.items() if refs == keys]


def _declined(db, who, notes):
    return any(state in ("rejected", "undone") for _, state in _siblings(db, who, notes))


def _put(db, who, event, notes, spans, route, *, binding="", findings=(), job_id=None):
    from memory import digest, new_id, stamp

    provider, task, why = route
    if why != "handoff" and _declined(db, who, notes):
        return False
    if event["trigger"] == "review" and why == "related" and not _literal_pair(notes):
        return False
    refs = [(n["event"]["id"], n["id"], n["revision"], a, b)
            for n, (a, b) in zip(notes, spans, strict=True)]
    # Authorization and endpoint bindings are rechecked separately. Switching a
    # provider or resuming a paused mode must not mint a new billable input.
    key = digest(json.dumps([task, provider == "local", refs]))
    daily_page = event["trigger"] == "daily" and why in ("daily_full","daily_map","instant_map")
    if daily_page:
        # A distinct authorised day and briefing. The calendar and the
        # request fingerprint both prevent same-day replay.
        key = digest(json.dumps(["daily-page",binding,refs]))
    if why == "handoff":
        key = digest(json.dumps(["handoff", refs]))
    if provider != "local" and not daily_page:
        # A routing refinement must not bill the same ordered material under
        # another goal. Include fingerprints emitted by earlier versions.
        keys = [digest(json.dumps([goal, False, refs]))
                for goal in ("organize", "relations", "progress", "audit")]
        old = db.execute("""SELECT t.job,t.state,t.generation,l.job AS reserved FROM managed_tasks t
            LEFT JOIN agent_ledger l ON l.project=t.project AND l.owner=t.owner AND l.job=t.job
            WHERE t.project=? AND t.owner=? AND t.fingerprint IN (?,?,?,?)
            ORDER BY reserved IS NOT NULL DESC""", (*who, *keys)).fetchall()
        if any(r["reserved"] or r["state"] in ("unknown", "rejected", "undone", "running") for r in old):
            return False
        same = [r for r in old if r["generation"] == event["generation"]]
        if same:
            if len(same) != 1 or same[0]["state"] != "stale":
                return False
            r = same[0]
            # _message already revalidated the complete material. Only
            # unreserved stale rows may re-enter the dispatch queue.
            db.execute("""UPDATE managed_tasks SET state='queued',provider=?,task=?,route=?,
                fingerprint=?,binding=?,reason=?,due=0,updated=? WHERE job=?""",
                (provider, task, why, key, binding, why, stamp(), r["job"]))
            return True
    # Input-revision dedup covers symmetric neighbors, cursor restarts and due
    # reviews. A grant change cannot silently re-submit an uncertain charge.
    if db.execute("""SELECT 1 FROM managed_tasks t WHERE t.project=? AND t.owner=? AND t.fingerprint=?
            AND (t.generation=? OR t.state IN ('rejected','undone') OR EXISTS (
                SELECT 1 FROM agent_ledger l WHERE l.project=t.project AND l.owner=t.owner
                AND l.job=t.job AND l.provider=t.provider)) LIMIT 1""",
            (*who, key, event["generation"])).fetchone():
        return False
    job, at = job_id or new_id(), stamp()
    state = "queued" if provider != "local" else "pending" if findings else "done"
    reason = why
    if why == "handoff":
        state = "done"
    if provider == "local" and why == "related" and not _strong_pair(db, who, notes):
        state, reason = "done", "local_hint"
    db.execute("""INSERT INTO managed_tasks(job,project,owner,generation,task,provider,route,
        trigger,fingerprint,binding,state,reason,findings,created,updated)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (job, *who, event["generation"], task, provider, why, event["trigger"], key, binding,
         state, reason, json.dumps(list(findings)), at, at))
    db.executemany("INSERT INTO managed_refs VALUES(?,?,?,?,?,?,?)",
                   [(job, i, *r) for i, r in enumerate(refs)])
    return True


def _message(db, who, queue, provider, task, notes, spans):
    import agent_models
    import automation_policy
    import managed_evidence as evidence

    branches = {evidence.branch(n) for n in notes}
    if None in branches or len(branches) != 1:
        return None
    if (not automation_policy.cloud_allowed(db, who, queue, provider, [n["event"] for n in notes])
            or any(not evidence.cloud_safe(n) or evidence.has_brief(db, who, n) for n in notes)):
        return None
    providers = queue.providers_for(who)
    try:
        message = agent_models.preview(evidence.excerpts(notes, spans), task, provider, providers)
        if (len(notes) == 1 and notes[0]["event"]["source"] == "learning"
                and notes[0]["kind"] in ("preference", "decision") and len(notes[0]["body"]) <= 120
                and len(notes[0]["title"]) <= 60):
            # Keep normalized, already-confirmed labels out of the free-text
            # channel. The only dynamic instruction is a closed enum.
            from memory import digest

            kind = notes[0]["kind"]
            message["system"] += (
                f"。编号 1 是本人已确认并规范化的 {kind}，只核对它的语义类别。"
                f"一致时 kind 必须为 {kind}，title、body 逐字复制输入，包括标点，"
                'evidence 只给一条，source 为 1，quote 完整复制 body。'
                '若不符合该类别或有冲突，返回 {"proposals":[]}。'
            )
            message["fingerprint"] = digest(json.dumps([message["fingerprint"], message["system"]]))
        return evidence.history_message(message, notes, spans)
    except ValueError:
        return None


def _due_progress(db, who, event, note):
    """Recover an uncovered progress review from a still-live incremental handoff."""
    import managed_evidence as evidence
    import project_evidence

    record = note.get("record") or {}
    proof = record.get("evidence", "").strip()
    if (record.get("stage") not in ("tested", "implemented") or not proof
            or proof not in note["body"] or event["action"] == "historical"):
        return []
    cue = evidence.handoff(db, who, note)
    if (not cue or cue[2] != record["stage"]
            or project_evidence.direct(dict(note, strength=3, decision="")) != cue[2]):
        return []
    # A handoff is a read-only clue, not a prior acceptance. Require its
    # original pairing and scope, and never compete with another live review.
    rows = db.execute("""SELECT t.route,t.trigger,t.state,t.binding FROM managed_tasks t
        JOIN managed_refs r ON t.job=r.job WHERE r.note=? AND r.revision=? AND r.event=?
        AND t.project=? AND t.owner=? AND t.generation=?""",
        (note["id"], note["revision"], event["id"], *who, event["generation"]))
    has_handoff = False
    for row in rows:
        if row["state"] in ("queued", "running", "pending", "accepted", "rejected", "undone"):
            return []
        if (row["route"] == "handoff" and row["trigger"] == "incremental"
                and row["state"] == "done" and row["binding"] == cue[0]):
            has_handoff = True
    if not has_handoff:
        return []
    findings = evidence.maintenance_finding(note, cue)
    return findings if findings and findings[0]["kind"] == "event" else []


def _schedule(db, who, queue, event, note, notes, rule, initial_cue, covered=()):
    import automation_policy
    import managed_evidence as evidence

    # Incremental, read-only projection. Never schedule a second model task
    # for the brief or give an unpaired or historical event new authority.
    cue = initial_cue if initial_cue and evidence.handoff(db, who, note) == initial_cue else None
    if cue:
        _put(db, who, event, [note], [(0, len(note["body"]))],
             ("local", "audit" if rule == "conflict" else "progress", "handoff"), binding=cue[0])
    # Additional deterministic classifications can narrow cloud work, never
    # authorize a different model or a larger batch than the original route.
    original = rule
    if len(notes) == 2:
        rule = evidence.pair_rule(notes, rule)
    # Do not issue a parallel generic neighbor review or create an inbox
    # placeholder which would suppress the SOTA result for this same pair.
    if (rule=="related" and len(notes)==2 and all(n["id"] in covered for n in notes)
            and not _literal_pair(notes) and evidence.route(notes,rule)[1]!="audit"):
        return "model_queued"
    local = evidence.local_findings(notes, rule)
    task = "audit" if rule == "conflict" else "relations" if rule else "organize"
    binding = ""
    if not local and len(notes) == 1 and event["trigger"] == "review":
        local = _due_progress(db, who, event, note)
        if local:
            binding = evidence.learning_binding(db, who, note)
            task = "progress"
    elif (not local and len(notes) == 1 and event["trigger"] == "incremental"
            and note["event"]["source"] in ("writer", "learning")
            and not automation_policy.cloud_allowed(
                db, who, queue, evidence.route(notes, rule)[0], [note["event"]])):
        binding = evidence.learning_binding(db, who, note)
        local = evidence.maintenance_finding(note, cue) if binding else []
        if local and local[0]["kind"] == "event":
            task = "progress"
    _put(db, who, event, notes, [(0, len(n["body"])) for n in notes],
         ("local", task, rule or "classified"), findings=local, binding=binding or "")
    if event["trigger"] == "review":
        return "due_checked"
    if _declined(db, who, notes):
        return "already_checked"
    if rule != original or rule == "duplicate" or automation_policy.mode(db, who) == "local":
        return rule or "classified"
    if evidence.has_brief(db, who, note):
        return "brief_override"
    if not evidence.cloud_safe(note):
        return "content_guard"
    # A neighbor with weaker permissions can never expand a cloud grant. Do
    # not send just one side of a conflict if the other side cannot be shared.
    route = evidence.route(notes, rule)
    if len(notes) > 1 and (not evidence.pages(notes)
            or not automation_policy.cloud_allowed(db, who, queue, route[0], [n["event"] for n in notes])
            or any(not evidence.cloud_safe(n) or evidence.has_brief(db, who, n) for n in notes)):
        if route[0] == "astra":
            return "neighbor_scope"
        notes = [note]
        route = evidence.route(notes, "")
    if not automation_policy.cloud_allowed(db, who, queue, route[0], [n["event"] for n in notes]):
        return ("origin_unverified" if note["event"]["source"] in ("system", "studio")
                else "provider_scope")
    if (cue and route[1] in ("organize", "relations") and all(
            n["topic"] == note["topic"] and n["explicit"] and n["event"]["source"] in ("writer","learning")
            for n in notes)):
        route = route[0], "progress", "timeline" if len(notes) > 1 else "project"
    pages = evidence.pages(notes)
    if not pages or (evidence.historical(notes) and len(pages) != 1):
        return "input_limit"
    queued = False
    for spans in pages:
        message = _message(db, who, queue, route[0], route[1], notes, spans)
        if not message:
            return "content_guard"
        queued |= _put(db, who, event, notes, spans, route, binding=message["fingerprint"])
    return "model_queued" if queued else "already_checked"


def _analyze(queue, who, event):
    import agent_tools
    import evolution
    import managed_evidence as evidence
    import memory_events as events
    from file_guard import local_scan

    import instant_links
    store = queue.store
    plan = None
    # No writer lock while resolving local vector candidates. Re-read every
    # referenced revision after entering the transaction that saves the result.
    with store.search_gate, store.db() as db, local_scan():
        db.execute("BEGIN")
        if not _active(db, who, event["generation"]):
            return False
        hints = evidence.weights(db, who)
        try:
            note = evidence.source(db, who, event, hints)
            cue = evidence.handoff(db, who, note) if event["trigger"] == "incremental" else None
            rule, notes = evidence.neighbor(db, store, who, note, hints)
        except agent_tools.Obsolete:
            notes = []
        if notes and rule not in ("conflict", "duplicate"):
            try:
                plan = instant_links.plan(db, queue, who, event, hints)
            except (agent_tools.Obsolete, ValueError, PermissionError):
                pass  # Ineligible or unavailable. Preserve ordinary local maintenance.
    with store.db(True) as db, local_scan():
        if not _active(db, who, event["generation"]):
            return False
        if not notes:
            local = db.execute("""SELECT 1 FROM agent_private WHERE project=? AND owner=? AND note=?""",
                               (*who, event["note"])).fetchone()
            events.finish(db, who, event, "ignored", reason="kept_local" if local else "restricted")
            return False
        try:
            hints = evidence.weights(db, who)
            current = [evidence.source(db, who, n["event"], hints) for n in notes]
        except agent_tools.Obsolete:
            events.finish(db, who, event, "retry", reason="stale", due=0)
            return False
        db.execute("SAVEPOINT managed_result")
        primary = next(n for n in current if n["id"] == event["note"])
        if not evolution.reviewable(db, who, current):
            events.finish(db, who, event, "ignored", reason="restricted")
            return False
        covered = instant_links.enqueue(db, queue, who, event, plan) if plan else set()
        reason = _schedule(db, who, queue, event, primary, current, rule, cue, covered)
        if covered:
            reason = "model_queued"
        # Deep reviews do not need fresh model calls for the same evidence.
        conflict = db.execute("""SELECT 1 FROM managed_refs r JOIN managed_tasks t ON r.job=t.job
            WHERE r.note=? AND r.revision=? AND t.generation=? AND t.route='conflict'
              AND t.provider='local' AND t.state='pending' LIMIT 1""", (event["note"], event["revision"], event["generation"]))
        days = cadence(db, who)["conflict_days" if conflict.fetchone() else "review_days"]
        due = int(time.time()) + 86400 * days
        if not events.finish(db, who, event, "done", reason=reason, due=due):
            db.execute("ROLLBACK TO managed_result")
            return False
        return reason == "model_queued"


def _local(queue):
    import automation_policy as policy
    import memory_events as events

    with queue.store.db() as db:
        owners = [who for who in policy.targets(db)
                  if events.has_work(db, who, policy.generation(db, who))]
    if not owners:
        return False
    # Round-robin across enabled owners; a long backfill cannot monopolize
    # the existing local worker or stop user requests from being served.
    offset = getattr(queue, "_managed_offset", 0) % len(owners)
    for i, who in enumerate(owners[offset:] + owners[:offset]):
        with queue.store.db(True) as db:
            version = policy.generation(db, who)
            if not _active(db, who, version):
                continue
            progress = events.prepare(db, who, version, limit=24)
            claimed = events.claim(db, who, version, limit=4)
        if not claimed and not any(progress[k] for k in ("scanned", "incremental", "review")):
            continue
        queue._managed_offset = offset + i + 1
        for event in claimed:
            if queue.stop.is_set():
                break
            try:
                if _analyze(queue, who, event):
                    queue.wake[True].set()
            except Exception as exc:
                LOG.warning("Local maintenance deferred (%s)", type(exc).__name__)
                with queue.store.db(True) as db:
                    state = "failed" if event["attempts"] >= 3 else "retry"
                    events.finish(db, who, event, state, reason="local_error")
        return True
    return False


def batch(queue, cloud):
    if queue.stop.is_set():
        return False
    return _cloud(queue) if cloud else _local(queue)


def _inputs(db, who, queue, row, *, hints=None, verified=None):
    """Identical authorization path at dispatch, return, review and display."""
    import agent_tools
    import evolution
    import managed_evidence as evidence
    import memory_events

    if not _active(db, who, row["generation"]):
        raise agent_tools.Obsolete
    refs = list(db.execute("SELECT * FROM managed_refs WHERE job=? ORDER BY position", (row["job"],)))
    if not refs:
        raise agent_tools.Obsolete
    notes, spans = [], []
    if hints is None:
        hints = evidence.weights(db, who)
    if row["trigger"] == "daily":
        if row["route"].startswith("daily_"):
            import daily_full
            return daily_full.child_inputs(db,who,queue,row,refs,hints,verified)
        import daily_evidence
        return daily_evidence.inputs(db, who, queue, row, refs, hints, verified)
    for ref in refs:
        event = memory_events.lookup(db, who, ref["note"], ref["revision"])
        if not event or event["id"] != ref["event"]:
            raise agent_tools.Obsolete
        note = evidence.source(db, who, event, hints)
        if row["trigger"] == "curator":
            import catalog_source

            # Match consult's original source checks even if a re-pair, owner
            # exclusion or grant change races the managed model queue.
            live = (evidence.learning_binding(db, who, note) if event["source"] == "writer"
                    else catalog_source.eligible(db, who, event))
            if not live or db.execute("""SELECT 1 FROM catalog_exclusions
                    WHERE project=? AND owner=? AND note=? AND revision=?""",
                    (*who, ref["note"], ref["revision"])).fetchone():
                raise agent_tools.Obsolete
        notes.append(note)
        spans.append((ref["start"], ref["stop"]))
    if (not evolution.reviewable(db, who, notes)
            or row["state"] in ("queued", "running", "pending") and _declined(db, who, notes)):
        raise agent_tools.Obsolete
    if (row["provider"] == "local" and row["route"] == "classified" and row["binding"]
            and (len(notes) != 1 or row["binding"] != evidence.learning_binding(db, who, notes[0]))):
        raise agent_tools.Obsolete
    message = None
    if row["provider"] != "local":
        message = _message(db, who, queue, row["provider"], row["task"], notes, spans)
        if not message:
            raise agent_tools.Obsolete
        previous = message.pop("previous_binding", None)
        if previous and row["state"] == "queued" and not evidence.whole(notes, spans):
            raise agent_tools.Obsolete
        if message["fingerprint"] != row["binding"]:
            # Existing reviewed results still use the original contract.
            # Only _reserve may upgrade a queued job, after all live checks.
            if not previous or previous != row["binding"] or row["state"] not in (
                    "queued", "pending", "accepted"):
                raise agent_tools.Obsolete
    return notes, spans, message


def _history_cooldown(db, who, provider, binding):
    """Count settled failures only for this exact prompt/schema version."""
    if not binding.startswith("history-"):
        return False
    pattern = binding.partition(":")[0] + ":%"
    recent = db.execute("""SELECT l.status,d.diagnostic,CAST(strftime('%s',t.updated) AS INTEGER) AS at
        FROM agent_ledger l JOIN managed_tasks t ON t.job=l.job
        JOIN agent_dispatch d ON d.job=l.job AND d.provider=l.provider
        WHERE l.project=? AND l.owner=? AND l.provider=? AND l.status<>'running'
          AND t.binding LIKE ? ORDER BY l.seq DESC LIMIT 3""", (*who, provider, pattern)).fetchall()
    if len(recent) != 3 or not all(r["status"] == "invalid" and r["diagnostic"] == "evidence"
                                   for r in recent):
        return False
    due = recent[0]["at"] + 300
    if due <= time.time():
        return False
    db.execute("""UPDATE managed_tasks SET due=max(due,?)
        WHERE project=? AND owner=? AND provider=? AND state='queued' AND binding LIKE ?""",
        (due, *who, provider, pattern))
    return True


def _reserve(queue):
    import daily_full
    import automation_hold
    import agent_ledger
    import agent_policy
    import agent_tools
    from file_guard import local_scan
    from memory import stamp

    sql = f"""SELECT * FROM managed_tasks WHERE state='queued' AND due<=? {automation_hold.MANAGED_READY}
             ORDER BY created,rowid LIMIT 1"""
    with queue.store.db() as db:
        candidate = db.execute(sql, (time.time(),)).fetchone()
        if not candidate:
            return None
    prepared = None
    if candidate["route"] in daily_full.ROUTES:
        try:
            prepared = daily_full.prepare(queue,candidate)
        except (agent_tools.Obsolete, ValueError, PermissionError):
            pass
    with queue.store.db(True) as db, local_scan():
        row = db.execute(sql, (time.time(),)).fetchone()
        if not row or queue.stop.is_set() or row["job"]!=candidate["job"]:
            return None
        who = row["project"], row["owner"]
        job, provider = row["job"], row["provider"]
        try:
            if row["route"] in daily_full.ROUTES:
                notes,spans,message = daily_full.check(db,who,queue,row,prepared)
            else:
                notes, spans, message = _inputs(db, who, queue, row)
            if row["route"] not in daily_full.ROUTES and message["fingerprint"] != row["binding"]:
                upgraded = db.execute("""UPDATE managed_tasks SET binding=?
                    WHERE job=? AND state='queued' AND binding=?
                    AND NOT EXISTS (SELECT 1 FROM agent_ledger WHERE job=?)
                    AND NOT EXISTS (SELECT 1 FROM agent_dispatch WHERE job=?)""",
                    (message["fingerprint"], job, row["binding"], job, job))
                if not upgraded.rowcount:
                    raise agent_tools.Obsolete
                row = db.execute("SELECT * FROM managed_tasks WHERE job=?", (job,)).fetchone()
            if _history_cooldown(db, who, provider, row["binding"]):
                return False
            import model_roles
            if row["route"] in daily_full.ROUTES:
                model, _ = daily_full.sota_review.selected(db,who,queue)
            else:
                model = model_roles.selected(db,who,queue,provider)
            agent_policy.admit(db, who, job, provider, model.model, message, destination=model)
        except agent_tools.Obsolete:
            _set(db, job, "stale", "authorization")
            return False
        except agent_ledger.BudgetExceeded:
            # Admission failed before dispatch. A reservation, even without
            # a settled token count, must never be retried.
            if db.execute("SELECT 1 FROM agent_ledger WHERE job=?", (job,)).fetchone():
                _set(db, job, "unknown", "interrupted")
            else:
                db.execute("""UPDATE managed_tasks SET due=?,reason='budget',updated=? WHERE job=?""",
                           (int(time.time()) + 300, stamp(), job))
            return False
        db.execute("""UPDATE managed_tasks SET state='running',updated=?,
            wait_ms=max(0,round((julianday('now')-julianday(created))*86400000)) WHERE job=?""",
            (stamp(), job))
        return row, who, model, notes, spans, message


def _settle(queue, who, row, status, usage, elapsed, actual, reason, findings, *, prepared=None):
    import daily_full
    import agent_policy
    import agent_tools
    from file_guard import local_scan

    job, provider = row["job"], row["provider"]
    # A pause, removal or revision change can revoke the result, never its cost.
    with queue.store.db(True) as db:
        if reason == "unavailable" and not usage and actual is None:
            # agent_models._send emits unavailable ONLY before opening HTTP.
            # Release this unused hold atomically, never a settled ledger row.
            import managed_evidence
            if managed_evidence.release_unsent(db, who, job, provider):
                db.execute("""UPDATE managed_tasks SET state='queued',due=?,reason='unavailable'
                    WHERE job=? AND state='running'""", (int(time.time()) + 300, job))
                return
        agent_policy.finish(db, who, job, provider, status, usage, elapsed, actual,
                            None if status == "ok" else reason)
        if status == "error" and db.execute(
                "SELECT 1 FROM managed_tasks WHERE job=? AND state='running'", (job,)).fetchone():
            # Delay remaining work on the affected route. Never replay a request
            # which may have reached its destination or try another provider.
            cooldown = 300 if reason in ("auth", "unavailable", "rate") else 60
            db.execute("""UPDATE managed_tasks SET due=? WHERE project=? AND owner=?
                AND provider=? AND state='queued'""", (int(time.time()) + cooldown, *who, provider))
    with queue.store.db(True) as db, local_scan():
        live = db.execute("SELECT state FROM managed_tasks WHERE job=?", (job,)).fetchone()
        if not live or live[0] != "running":
            return
        try:
            if row["route"] in daily_full.ROUTES:
                notes,rows,_ = daily_full.check(db,who,queue,row,prepared)
                if status == "ok":
                    daily_full.publish(db,who,queue,row,notes,rows,findings)
                    return
            else:
                _inputs(db, who, queue, row)
        except agent_tools.Obsolete:
            _set(db, job, "stale", "authorization")
            return
        if status == "ok":
            _set(db, job, "pending" if findings else "done", reason, findings)
        else:
            _set(db, job, "unknown" if reason in ("timeout", "model", "interrupted") else "failed", reason)
            if status == "invalid" and reason == "evidence":
                _history_cooldown(db, who, provider, row["binding"])


def _cloud(queue):
    import daily_full
    import agent_models as models
    import agent_tools
    import managed_evidence as evidence
    from file_guard import local_scan

    work = _reserve(queue)
    if not work:
        return work is False
    row, who, model, notes, spans, message = work
    provider = row["provider"]
    start = time.monotonic()
    actual, usage, findings = None, {}, []
    status, reason = "error", "model"
    try:
        reply = models.role_complete(provider,model,message)
        usage = reply.usage
        if reply.actual not in models.versions(model.model):
            raise models.CallError("mismatch", usage=usage)
        actual = reply.actual
        with local_scan():
            if row["route"] in daily_full.ROUTES:
                import daily_prompt
                findings, issues = daily_prompt.validate(reply.item,spans,independent=True), []
            elif row["trigger"] == "daily" and len(notes) == 2:
                import daily_evidence
                findings, issues = daily_evidence.assess(reply.item, row, spans)
            else:
                findings, issues = evidence.assess(reply.item, row["task"], notes, spans, row["route"])
        status = "ok"
        reason = "review" if findings else "no_findings"
        if "conflict" in issues:
            reason = "conflict"
    except models.CallError as exc:
        usage = exc.usage
        actual = exc.actual if exc.actual in models.versions(model.model) else None
        if exc.code in ("auth", "unavailable", "rate", "timeout", "invalid", "mismatch"):
            reason = exc.code
        status = "invalid" if reason in ("invalid", "mismatch") else "error"
    except ValueError:
        status, reason = "invalid", "evidence"
    except Exception:
        # No provider text, rejected proposal or unbounded error enters storage.
        pass
    elapsed = round((time.monotonic() - start) * 1000)
    _settle(queue, who, row, status, usage, elapsed, actual, reason, findings,
            prepared=(spans,message) if row["route"] in daily_full.ROUTES else None)
    return True


def _summary(db, who, row):
    import agent_policy

    steps = agent_policy.steps(db, who, row["job"]) if row["provider"] != "local" else []
    last = steps[-1] if steps else {}
    if row["binding"].startswith("agenda:"):
        parent = db.execute("""SELECT returned_model FROM agent_dispatch d JOIN agent_ledger l USING(job,provider)
            WHERE d.job=? AND l.project=? AND l.owner=? AND d.provider='astra' AND l.status='ok'""",
            (row["binding"].split(":")[1],*who)).fetchone()
        if parent:
            last = dict(last, returned_model=parent[0])
    return dict({k: row[k] for k in ("job", "task", "provider", "route", "trigger", "state", "reason",
                                     "created", "updated", "wait_ms", "generation")},
                model=last.get("returned_model"),
                usage=last.get("usage", {}),
                elapsed_ms=last.get("elapsed_ms"))


def overview(db, who):
    """Reference-free counters for the current policy, plus durable billing."""
    import agent_policy
    import automation_policy

    out = dict.fromkeys(STATES, 0)
    out.update(usage=[], reasons={}, recent=[])
    if not db.execute("SELECT 1 FROM members WHERE project=? AND user=?", who).fetchone():
        return out
    out["cadence"] = cadence(db, who)
    scope = (*who, automation_policy.generation(db, who))
    for state, reason, count in db.execute("""SELECT state,reason,count(*) FROM managed_tasks
            WHERE project=? AND owner=? AND generation=? GROUP BY state,reason""", scope):
        out[state] += count
        out["reasons"][reason] = out["reasons"].get(reason, 0) + count
    for row in db.execute("""SELECT * FROM managed_tasks WHERE project=? AND owner=? AND generation=?
            ORDER BY updated DESC,rowid DESC LIMIT 12""", scope):
        out["recent"].append(_summary(db, who, row))
    limits = agent_policy.read(db, who)
    for r in db.execute("""SELECT t.provider,t.task,d.returned_model AS model,count(*) calls,
            sum(l.input_tokens) input_tokens,sum(l.output_tokens) output_tokens,sum(l.total_tokens) total_tokens,
            sum(l.status IN ('error','invalid','interrupted')) errors,sum(l.total_tokens IS NULL) unknown,
            sum(l.elapsed_ms) elapsed_ms FROM managed_tasks t
            JOIN agent_ledger l ON l.job=t.job AND l.project=t.project AND l.owner=t.owner AND l.provider=t.provider
            LEFT JOIN agent_dispatch d ON d.job=t.job AND d.provider=t.provider
            WHERE t.project=? AND t.owner=? GROUP BY 1,2,3 ORDER BY 1,2,3""", who):
        rate = getattr(limits, r["provider"])
        estimate = None
        if not r["unknown"] and rate.input_rate is not None and rate.output_rate is not None:
            estimate = round((r["input_tokens"] * rate.input_rate + r["output_tokens"] * rate.output_rate) / 1e6, 6)
        out["usage"].append(dict(r, estimated_usd=estimate))
    return out


# Keep the model receipt immutable. Project only reversible private links from
# live evidence, so losing a grant never leaves an automatic decision behind.
AUTO_LINKS = {"daily_theme": "共同主题", "daily_supplement": "相互补充",
              "daily_duplicate": "疑似重复", "daily_cross": "跨项目参考"}


def automatic_effect(db, who, row, notes, spans):
    """Only after _inputs verified both revisions, parent receipt and live consent."""
    import automation_hold
    import evolution
    import sota_review
    import managed_evidence
    if (row["state"] != "pending" or row["provider"] != "astra" or row["trigger"] != "daily"
            or row["route"] not in AUTO_LINKS or row["reason"] != "review" or len(notes) != 2
            or automation_hold.suspended(db, who) or automation_hold.daily_paused(db, who)
            or not sota_review.auto_enabled(db, who)
            or managed_evidence.pair_rule(notes, "related") == "conflict"):
        return None
    for note in notes:
        if db.execute("""SELECT 1 FROM managed_refs r JOIN managed_tasks t USING(job)
                WHERE r.note=? AND r.revision=? AND t.project=? AND t.owner=? AND t.generation=?
                AND t.state IN ('pending','accepted') AND (t.reason='conflict' OR t.route IN
                ('conflict','daily_conflict') OR t.task='audit') LIMIT 1""",
                (note["id"], note["revision"], *who, row["generation"])).fetchone():
            return None
    effect = evolution._reviewed_effect(row, notes, spans)
    if effect and effect["effect"] == "relation":
        effect.update(automatic=True, relation=row["route"][6:], label="SOTA 自动关联 · " + AUTO_LINKS[row["route"]])
        return effect


def suggestions(db, who, queue, *, offset=0, limit=20, bucket="all", first_page=False):
    """Private, live evidence only. Page after authorization, never before."""
    import agent_tools
    import automation_policy
    import managed_evidence as evidence
    from file_guard import local_scan

    if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 50:
        raise ValueError("请核对分页范围")
    verified = {} if db.in_transaction else None
    counts = dict(manual=0, automatic=0, accepted=0)
    out = dict(items=[], offset=offset, limit=limit, total=0, counts=counts, bucket=bucket)
    version = automation_policy.generation(db, who)
    if not _active(db, who, version):
        return out
    with local_scan():
        hints = evidence.weights(db, who)
        for row in db.execute("""SELECT * FROM managed_tasks WHERE project=? AND owner=? AND generation=?
                AND state IN ('pending','accepted')
                ORDER BY CASE WHEN reason='conflict' OR route='daily_conflict' THEN 0 ELSE 1 END,
                updated DESC,rowid DESC""", (*who, version)):
            try:
                notes, spans, _ = _inputs(db, who, queue, row, hints=hints, verified=verified)
                effect = automatic_effect(db, who, row, notes, spans)
            except agent_tools.Obsolete:
                continue
            group = "automatic" if effect else "accepted" if row["state"] == "accepted" else "manual"
            counts[group] += 1
            if bucket not in ("all", group):
                continue
            if offset <= out["total"] < offset + limit:
                claims = evidence.render(json.loads(row["findings"]), notes)
                item = dict(_summary(db, who, row), suggestions=claims, bucket=group)
                if effect:
                    item["effect"] = effect
                out["items"].append(item)
            out["total"] += 1
            # A first paint can stop at the last visible card. Never expose
            # interim counts or infer totals from unverified database rows.
            if first_page and not offset and len(out["items"]) == limit:
                return dict(out, partial=True, total=None, counts=None)
    return out


def review(db, who, queue, job, op):
    """Caller holds the owner-authorized write transaction. Never writes facts."""
    import agent_tools
    import evolution
    from file_guard import local_scan

    allowed = {"dismiss_link": ("pending","cancelled"), "accept": ("pending", "accepted"), "reject": ("pending", "rejected"),
               "undo": ("accepted", "undone")}
    if op not in allowed:
        raise ValueError("请选择采纳、拒绝或撤销")
    old, new = allowed[op]
    row = db.execute("""SELECT * FROM managed_tasks WHERE project=? AND owner=? AND job=?
                         AND state=?""", (*who, job, old)).fetchone()
    if not row:
        raise ValueError("建议已变化，请刷新后核对")
    with local_scan():
        try:
            notes, spans, _ = _inputs(db, who, queue, row)
            if op == "dismiss_link":
                if not automatic_effect(db, who, row, notes, spans):
                    raise agent_tools.Obsolete
                _set(db, job, new, "dismissed_link")
                return dict(job=job, state=new)
            if op == "accept" and not evolution.reviewable(db, who, notes):
                raise agent_tools.Obsolete
        except agent_tools.Obsolete:
            raise ValueError("授权或引用已变化，请刷新后核对") from None
        _set(db, job, new, "owner_review", json.loads(row["findings"]) if op == "accept" else ())
        if op != "accept":
            # A running sibling still settles its ledger, but no result may
            # resurrect the refused proposal. Accepted decisions stay intact.
            for sibling, state in _siblings(db, who, notes):
                if state in ("pending", "queued", "running"):
                    _set(db, sibling, "stale", "owner_review")
    return dict(job=job, state=new)


def handoffs(db, who, *, limit=20):
    """Newest revision and its prior still-live neighbor per topic and branch.

    These private excerpts are transient suggestions. No auto-acceptance,
    mutation of milestones, or historical/model work at read time.
    """
    import agent_tools
    import automation_policy
    import managed_evidence as evidence
    from file_guard import local_scan

    generation = automation_policy.generation(db, who)
    if not _active(db, who, generation):
        return []
    groups = {}
    rows = db.execute("""SELECT t.* FROM managed_tasks t
        JOIN managed_refs r ON r.job=t.job AND r.position=0
        JOIN memory_events e ON e.id=r.event
        WHERE t.project=? AND t.owner=? AND t.generation=? AND t.provider='local'
          AND t.route='handoff' AND t.state='done' AND t.trigger='incremental'
        ORDER BY e.occurred DESC,e.seq DESC""", (*who, generation))
    with local_scan():
        hints = None
        for row in rows:
            if hints is None:
                hints = evidence.weights(db, who)
            try:
                notes, _, _ = _inputs(db, who, None, row, hints=hints)
                note, = notes
                cue = evidence.handoff(db, who, note)
            except agent_tools.Obsolete:
                continue
            if not cue or cue[0] != row["binding"]:
                continue
            _, branch, stage = cue
            key = note["topic"], branch
            if key not in groups and len(groups) >= limit:
                continue
            group = groups.setdefault(key, dict(topic=key[0], branch=branch, task="progress",
                                                 needs_review=True, evidence=[]))
            if len(group["evidence"]) >= 2:
                continue
            if row["task"] == "audit":
                group["task"] = "audit"
            event = note["event"]
            group["evidence"].append(dict(note=note["id"], revision=note["revision"],
                event=event["id"], source_event=event["source_event"], occurred=event["occurred"],
                source=event["source"], stage=stage, quote=note["body"] if len(note["body"]) <= 300 else "",
                record=bool(note["record"])))
    return list(groups.values())


def recovery_hints(db, who, limit=8):
    """Recompare a bounded window of historical receipts, never model output."""
    import agent_tools
    import automation_existing
    import automation_policy as policy
    import evolution
    import managed_evidence as evidence
    import memory_events
    from file_guard import local_scan

    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("请核对线索数量")
    version = policy.generation(db, who)
    if not _active(db, who, version) or policy.mode(db, who) != "managed":
        return []
    # Use old failures only as locators. A fresh explicit grant for this
    # exact historical event is required even after a generation change.
    refs = db.execute("""SELECT r.note,r.revision,r.event,max(l.seq) AS latest
        FROM managed_tasks t JOIN managed_refs r ON r.job=t.job
        JOIN agent_ledger l ON l.job=t.job AND l.project=t.project
            AND l.owner=t.owner AND l.provider=t.provider
        JOIN agent_dispatch d ON d.job=t.job AND d.provider=t.provider
        JOIN automation_existing a ON a.project=t.project AND a.owner=t.owner
            AND a.note=r.note AND a.generation=?
        WHERE t.project=? AND t.owner=? AND t.state='failed' AND t.reason='evidence'
          AND t.provider IN ('flash','astra') AND l.status='invalid' AND d.diagnostic='evidence'
          AND NOT EXISTS (SELECT 1 FROM managed_refs p JOIN managed_tasks c ON c.job=p.job
              WHERE p.note=r.note AND p.revision=r.revision AND c.project=t.project AND c.owner=t.owner
                AND c.state IN ('queued','running','pending','accepted','rejected','undone'))
        GROUP BY r.note,r.revision,r.event ORDER BY latest DESC,r.note LIMIT 64""",
        (version, *who)).fetchall()
    if not refs:
        return []

    groups = {}
    with local_scan():
        hints = evidence.weights(db, who)
        for ref in refs:
            event = memory_events.lookup(db, who, ref["note"], ref["revision"])
            if (not event or event["id"] != ref["event"]
                    or not automation_existing.allowed(db, who, event, version)):
                continue
            try:
                note = evidence.source(db, who, event, hints)
            except agent_tools.Obsolete:
                continue
            if (not evolution.reviewable(db, who, [note]) or not evidence.cloud_safe(note)
                    or evidence.has_brief(db, who, note) or len(note["project_keys"]) > 1):
                continue
            record = note["record"] or {}
            scope = (note["topic"], evidence.branch(note), agent_tools.group(record), record.get("stage"))
            key = (scope, note["kind"], agent_tools.comparable(note["body"]))
            groups.setdefault(key, []).append(note)

    out = []
    for (scope, _, _), group in groups.items():
        note = group[0]
        if len(group) > 1:
            kind, text = "duplicate", "多条历史记录正文一致，请核对是否重复。"
        elif any(evidence.explicit_relation([note, peer])
                 for (other, _, _), peers in groups.items() if other == scope and peers is not group
                 for peer in peers):
            kind, text = "related", "历史原文有明确的标题引用，请核对关联。"
        else:
            kind, text = "review", "历史整理未通过证据校验，请核对原始记录。"
        out.append(dict(id=note["id"], revision=note["revision"], kind=kind, text=text))
        if len(out) == limit:
            break
    return out
