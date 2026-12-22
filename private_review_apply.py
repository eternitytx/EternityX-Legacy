"""Apply a validated private review vote to existing IDs in the caller's transaction.

The scheduler revalidates the model, consent, source evidence and complete offered
reference set first. A failed precondition here is a conflict, never a local vote.
No provider text is accepted as replacement content, an identity or a grant.
"""
from contextlib import contextmanager
from datetime import datetime
import json
import time
import unicodedata

import dossier
import evolution
import file_guard
import managed_evidence
import memory_events
from memory import secret, stamp
from adapters.recall import drafts


LINKED = {"merge", "supplement", "replace", "duplicate"}
DECISIONS = LINKED | {"accept", "reject", "archive"}


class Conflict(ValueError):
    """A new authorized snapshot is required before applying a decision."""


def _require(ok):
    if not ok:
        raise Conflict("终审记录或关联依据已变化，保留原修订并重新核对。")


def _contains(value, depth=0):
    """Scan the complete decoded revision, not only the displayed string."""
    if depth > 64 or isinstance(value, (bytes, bytearray, memoryview)):
        return True
    if isinstance(value, dict):
        return any(_contains(k, depth+1) or _contains(v, depth+1) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_contains(item, depth+1) for item in value)
    if value is None:
        return False
    text = str(value)
    normal = unicodedata.normalize("NFKC", text)
    if file_guard.known(text) or (normal != text and file_guard.known(normal)):
        return True
    if "\\" in text and text.lstrip().startswith(("{", "[", '"')):
        try:
            return _contains(json.loads(text), depth+1)
        except json.JSONDecodeError:
            return False
        except RecursionError:
            return True
    return False


def _clean(note, record):
    # Only human-facing text goes through the pattern filter. Identifiers and
    # integrity fields are opaque and are still scanned for known values.
    _require(not _contains((note, record)))
    _require(drafts.safe(note["title"] + " " + note["body"])
             and all(drafts.safe(text) for text in (record or {}).values()))


def _head(db, who, uid, revision, status):
    _require(type(uid) is str and uid and type(revision) is int and revision > 0)
    note = db.execute("""SELECT n.* FROM notes n JOIN members m
        ON m.project=n.project AND m.user=n.owner
        WHERE n.project=? AND n.owner=? AND n.id=? AND n.revision=?
        AND n.scope='private' AND n.status=?""", (*who, uid, revision, status)).fetchone()
    _require(note is not None)
    note = dict(note)
    event = memory_events.lookup(db, who, uid, revision)
    _require(event and event["status"] == status and event["scope"] == "private")
    record = dossier.lookup(db, uid, revision)
    _clean(note, record)
    stored = db.execute("SELECT record FROM revisions WHERE note=? AND revision=?", (uid, revision)).fetchone()
    _require(stored and not _contains(stored[0]) and json.loads(stored[0]) == note)
    _require(not db.execute("""SELECT 1 FROM discovery_index
        WHERE project=? AND owner=? AND note=? AND decision='reject'
        UNION ALL SELECT 1 FROM atlas_entries e JOIN json_each(e.path) p JOIN atlas_labels l
        ON l.project=e.project AND l.owner=e.owner AND l.node=json_extract(p.value,'$[0]')
        WHERE e.project=? AND e.owner=? AND e.note=? AND e.revision=? AND l.locked=1""",
        (*who, uid, *who, uid, revision)).fetchone())
    # Optional tables are absent on bare or pre-Agent stores. Never silently
    # discard structured fields, source bindings or explicit exclusions.
    for table, where, args in (
        ("agent_private", "project=? AND owner=? AND note=?", (*who, uid)),
        ("catalog_exclusions", "project=? AND owner=? AND note=? AND revision=?", (*who, uid, revision)),
        ("r02_fields", "note=? AND revision=?", (uid, revision)),
    ):
        if memory_events._has(db, table):
            _require(not db.execute(f"SELECT 1 FROM {table} WHERE {where}", args).fetchone())
    return note, record, event


def _writer(db, who, event):
    _require(event and event["source"] == "writer" and event["scope"] == "private"
             and db.execute("""SELECT 1 FROM clients c
                 WHERE c.id=? AND c.project=? AND c.user=? AND c.access='write' AND c.private=1
                   AND (c.expires=0 OR c.expires>?)
                   AND NOT EXISTS(SELECT 1 FROM memory_revoked WHERE client=c.id)""",
                 (event["client"], *who, time.time())).fetchone())
    if memory_events._has(db, "memory_learning_fence"):
        _require(not db.execute("SELECT 1 FROM memory_learning_fence WHERE client=? AND max_seq>=?",
                                (event["client"], event["seq"])).fetchone())
    for table, disabled in (("learn_clients", "enabled<>1"), ("learn_installations", "paused<>0")):
        if memory_events._has(db, table):
            _require(not db.execute(f"SELECT 1 FROM {table} WHERE client=? AND "
                                    f"(project<>? OR owner<>? OR {disabled})", (event["client"], *who)).fetchone())


def _source(db, who, row):
    status = row["status"]
    _require((status, row["revision"]) in (("draft", 1), ("archived", 2), ("archived", 3), ("archived", 4)))
    note, record, event = _head(db, who, row["id"], row["revision"], status)
    _require(all(k in row and row[k] == v for k, v in note.items()))
    if status == "archived" and event["action"] == "reject":
        import private_review
        _require(private_review._rejected(db, who, note["id"]) and not record)
        event = memory_events.lookup(db, who, note["id"], 1)
    elif status == "archived":
        _require(row["revision"] == 2)
        # No owner archive, undo, old model decision or edited payload may
        # re-enter through this path. A draft_checks row was not always made.
        uid = note["id"]
        prior = db.execute("""SELECT r.record FROM revisions r
            JOIN revisions a ON a.note=r.note AND a.revision=2 AND a.actor='Recall 本地终审'
            JOIN astra_dispositions d ON d.target=r.note AND d.revision=1 AND d.lane='draft'
            WHERE r.note=? AND r.revision=1 AND d.project=? AND d.owner=?
              AND coalesce(d.model,'')=''
              AND d.outcome IN ('restricted','unsupported','conflict','budget','unavailable')""", (uid, *who)).fetchone()
        _require(prior and event["source"] == "system" and event["action"] == "archive")
        original = json.loads(prior[0])
        _require(original["status"] == "draft" and original["revision"] == 1
                 and dict(original, revision=2, status="archived", updated=note["updated"]) == note
                 and dossier.lookup(db, uid, 1) == record)
        event = memory_events.lookup(db, who, uid, 1)
    _writer(db, who, event)
    _require(event["status"] == "draft" and event["action"] == "create")
    return note, record, event


def _receipt(db, who, note):
    """The optional verified instant can narrow a decision, never grant access."""
    if memory_events._has(db, "draft_checks"):
        import draft_review

        row = db.execute("SELECT proof FROM draft_checks WHERE project=? AND owner=? AND note=?",
                         (*who, note["id"])).fetchone()
        if row:
            proof = json.loads(row[0])
            if (proof.get("id") == note["id"] and proof.get("event") == note["idem"]
                    and proof.get("digest") == draft_review.fingerprint(note)
                    and proof.get("evidence") == "verified" and proof.get("supported") is True):
                return proof
    return {}


def _scope(db, who, note, record):
    branch = managed_evidence.branch(dict(note, record=record))
    topic = (record or {}).get("topic") or _receipt(db, who, note).get("topic", "")
    if not topic:
        tag = db.execute("""SELECT topic FROM discovery_index WHERE project=? AND owner=?
            AND note=? AND revision=? AND (decision LIKE 'accept%' OR strength=3)""",
            (*who, note["id"], note["revision"])).fetchone()
        topic = tag[0] if tag else ""
    return topic, branch


def _same_scope(left, right):
    return left[1] == right[1] and (not left[0] or not right[0] or left[0] == right[0])


def _available(db, who, note, record, exclude=""):
    # Serialize exact-copy protection with the write. Near matches, identical
    # titles and opposing decisions are not evidence of identical content.
    scope = _scope(db, who, note, record)
    for row in db.execute("""SELECT * FROM notes WHERE project=? AND owner=? AND scope='private'
            AND status='active' AND id<>? AND instr(char(10)||body||char(10),char(10)||?||char(10))>0""",
            (*who, exclude, note["body"])):
        other = dossier.lookup(db, row["id"], row["revision"])
        _require(not _same_scope(scope, _scope(db, who, dict(row), other)))


def _target(db, who, source, record, uid, revision, decision):
    target, meta, event = _head(db, who, uid, revision, "active")
    if event["source"] in ("writer", "learning"):
        _require(memory_events.source_live(db, who, event))
    elif event["source"] == "system":
        _require(event["action"] in ("confirm", "restore", "merge"))
        origin = memory_events.lookup(db, who, uid, 1)
        _require(origin and origin["scope"] == "private")
        if origin["source"] != "studio":
            _writer(db, who, origin)
    else:
        _require(event["source"] == "studio")
    _require(not evolution.auto_locked(db, who, uid, revision)
             and managed_evidence.weights(db, who).get(uid, 1) > 0)
    scope = _scope(db, who, source, record)
    _require(scope[1] is not None and _same_scope(scope, _scope(db, who, target, meta)))
    if decision != "duplicate":
        # Structured statements have separate evidence and confirmation
        # semantics. Never transfer a confirmation to a new or expanded claim.
        _require(bool(meta) == bool(record))
        if meta:
            _require(meta["certainty"] == record["certainty"] == "reported"
                     and meta["topic"] == record["topic"] and (decision == "replace" or meta == record))
    if decision == "replace":
        # Time of re-review is not time of the user's decision. A late replay
        # must not silently retire a newer decision or a subsequent owner edit.
        previous = target["updated"]
        if event["source"] == "system" and event["action"] in ("confirm", "restore"):
            previous = _receipt(db, who, target).get("at") or target["created"]
        proposed = _receipt(db, who, source).get("at") or source["created"]
        _require(datetime.fromisoformat(proposed) >= datetime.fromisoformat(previous))
    return target, meta


def _write(db, store, actor, note, record, status, *, link="", action=None):
    updated = dict(note, revision=note["revision"] + 1, status=status, updated=stamp())
    if link:
        # Preserve the archived-to-current relationship without adding a
        # hidden historical ID to the current memory's retrieval graph.
        links = json.loads(updated["related"])
        if link not in links:
            _require(len(links) < 20)
            updated["related"] = json.dumps([*links, link])
    _clean(updated, record)
    _require(not _contains(actor["client"]))
    store._write_revision(db, actor, updated, record, action=action)
    return updated["revision"]


@contextmanager
def _transaction(db, who):
    _require(db.in_transaction)
    if memory_events._has(db, "automation_holds"):
        import automation_hold
        _require(not automation_hold.suspended(db, who) and not automation_hold.daily_paused(db, who))
    # A scheduler can catch a write error and commit a retry receipt without
    # committing half of a pair of revisions or their indexes and events.
    db.execute("SAVEPOINT private_review_apply")
    try:
        with file_guard.local_scan():
            yield
    except BaseException:
        db.execute("ROLLBACK TO private_review_apply")
        raise
    finally:
        db.execute("RELEASE private_review_apply")


def apply(db, store, who, row, decision, related_id="", related_revision=0):
    """The surrounding write transaction also owns the model and audit receipts."""
    _require(type(decision) is str and decision in DECISIONS)
    with _transaction(db, who):
        return _apply(db, store, who, dict(row), decision, related_id, related_revision)


def _continuation(db, who, row, previous_body, grant):
    """A later delivery can only extend the untouched result of this grant."""
    uid, rev = row["id"], row["revision"]
    note, record, event = _head(db, who, uid, rev, "active")
    _require(not record and all(row.get(k) == v for k, v in note.items())
             and note["body"] == previous_body and event["source"] == "system"
             and event["action"] in ("confirm", "restore", "merge")
             and not evolution.auto_locked(db, who, uid, rev)
             and managed_evidence.weights(db, who).get(uid, 1) > 0)
    _require(db.execute("""SELECT 1 FROM astra_review_log WHERE project=? AND owner=?
        AND target=? AND lane='draft' AND revision=? AND result_revision=?
        AND state='final' AND outcome='partial' AND model<>'' AND grant_hash=?""",
        (*who, uid, rev - 1, rev, grant)).fetchone())
    origin = memory_events.lookup(db, who, uid, 1)
    _writer(db, who, origin)
    _require(origin["status"] == "draft" and origin["action"] == "create" and event["batch"] == origin["id"])
    saved = db.execute("SELECT record FROM revisions WHERE note=? AND revision=1", (uid,)).fetchone()
    _require(saved and not dossier.lookup(db, uid, 1))
    original = json.loads(saved[0])
    _require(original["status"] == "draft" and original["revision"] == 1
             and dict(original, revision=rev, status="active", updated=note["updated"],
                      title=note["title"], body=previous_body) == note)
    return original, origin


def apply_partial(db, store, who, row, body, *, supported, previous_body=None, update=""):
    """Publish only validated original clauses. Never index a pending title."""
    import review_clauses
    import review_evidence
    import review_journal as journal

    with _transaction(db, who):
        row = dict(row)
        grant = journal.epoch(db, who)
        _require(grant and type(body) is str and body.strip() and len(body) <= 4000)
        if previous_body is None:
            original, record, origin = _source(db, who, row)
            _require(not record and body != original["body"])
        else:
            original, origin = _continuation(db, who, row, previous_body, grant)
        _require(review_evidence.summary_safe(original))
        _require(row["related"] == "[]")
        _clean(original, None)
        text = original["body"]
        if update:
            _require(previous_body is not None and db.execute("""SELECT 1 FROM draft_checks
                WHERE project=? AND owner=? AND note=? AND state='running'
                AND json_extract(proof,'$.continuation')=? AND json_extract(proof,'$.update_hash')=?""",
                (*who, row["id"], row["revision"], journal.digest(update))).fetchone())
        _require(review_clauses.reconstruct(text, supported, update=update) == body)
        if previous_body is not None and body != text:
            prior = journal.partial(db, who, row["id"], row["revision"])
            if prior and prior["reason"].startswith("v1/"):
                old = json.loads(prior["reason"][3:])[0]
                _require(review_clauses.reconstruct(text, old) == previous_body)
                _require(all(k in supported and (v.endswith("~") or not supported[k].endswith("~"))
                             for k, v in old.items()))
            else:
                lines = iter(body.split("\n"))
                _require(all(line in lines for line in previous_body.split("\n")))
        note = dict(original if previous_body is None else row, title=body.splitlines()[0][:80], body=body)
        _require(note["title"].strip() and not secret(note["title"] + " " + body)
                 and review_evidence.summary_safe(note))
        _clean(note, None)
        _available(db, who, note, None, note["id"])
        revision = note["revision"]
        if body != previous_body:
            actor = dict(project=who[0], user=who[1], access="studio", private=1,
                         client="Recall Astra 终审", batch=origin["id"])
            revision = _write(db, store, actor, note, None, "active",
                              action="merge" if previous_body is not None else None)
        return dict(outcome="partial", related_id="", revision=revision, related_revision=0)


def _apply(db, store, who, row, decision, related_id, related_revision):
    _require(type(related_id) is str and type(related_revision) is int)
    source, record, origin = _source(db, who, row)
    actor = dict(project=who[0], user=who[1], access="studio", private=1,
                 client="Recall Astra 终审", batch=origin["id"])
    if decision in LINKED:
        target, meta = _target(db, who, source, record, related_id, related_revision, decision)
    else:
        _require(not related_id and related_revision == 0)
    if decision in ("accept", "replace", "merge", "supplement"):
        _available(db, who, source, record)
    if decision in ("merge", "supplement"):
        body = target["body"] + "\n" + source["body"]
        _require(len(body) <= 4000 and not secret(target["title"] + " " + body))
        target = dict(target, body=body)
        _available(db, who, target, meta, related_id)

    if decision in ("merge", "supplement"):
        related_revision = _write(db, store, actor, target, meta, "active", action="merge")
    if decision in ("accept", "replace"):
        revision = _write(db, store, actor, source, record, "active")
    else:
        revision = _write(db, store, actor, source, record, "archived", link=related_id,
                          action="reject" if decision == "reject" else "archive")
    if decision == "replace":
        related_revision = _write(db, store, actor, target, meta, "archived", link=source["id"])
    return dict(outcome=decision, related_id=related_id, revision=revision, related_revision=related_revision)
