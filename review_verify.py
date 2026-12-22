"""Check effects inside the caller's savepoint, before publishing a decision."""
import json

import dossier
import memory_events
import review_clauses


def _require(ok):
    if not ok:
        raise ValueError("终审结果与实际修订不一致，须回滚本次变更")


def _saved(db, who, uid, revision):
    row = db.execute("SELECT record,actor FROM revisions WHERE note=? AND revision=?",
                     (uid, revision)).fetchone()
    _require(row)
    note = json.loads(row["record"])
    _require((note["project"], note["owner"]) == who and note["scope"] == "private"
             and note["id"] == uid and note["revision"] == revision)
    return note, row["actor"]


def _check(db, who, before, status, event_action, batch, *, link="", **changes):
    uid, rev = before["id"], before["revision"]
    current = db.execute("SELECT * FROM notes WHERE project=? AND owner=? AND id=? AND scope='private'",
                         (*who, uid)).fetchone()
    _require(current)
    if not event_action:  # A duplicate leaves the target untouched.
        _require(dict(current) == before)
        return
    expected = dict(before, revision=rev+1, updated=current["updated"], status=status, **changes)
    if link:
        related = json.loads(before["related"])
        if link not in related:
            related.append(link)
            expected["related"] = json.dumps(related)
    saved, actor = _saved(db, who, uid, rev+1)
    _require(dict(current) == expected == saved and actor == "Recall Astra 终审")
    _require(dossier.lookup(db, uid, rev) == dossier.lookup(db, uid, rev+1))
    event = memory_events.lookup(db, who, uid, rev+1)
    _require(event and event["source"] == "system" and event["scope"] == "private"
             and event["status"] == status and event["action"] == event_action and event["batch"] == batch)
    vector = db.execute("SELECT rev FROM indexdb.vectors WHERE id=?", (uid,)).fetchone()
    _require((vector and vector[0] == rev+1) if status == "active" else vector is None)


def verify(db, who, note, vote, result, action):
    """Reconstruct both sides from immutable revisions, not the write result."""
    try:
        _verify(db, who, note, vote, result, action)
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ValueError("审核结果或修订不完整") from exc


def _verify(db, who, note, vote, result, action):
    _require(db.in_transaction and action in ("accept", "partial", "duplicate", "replace",
                                             "merge", "supplement", "reject", "archive"))
    uid, rev = note["id"], note["revision"]
    before, _ = _saved(db, who, uid, rev)
    _require(all(note[k] == v for k, v in before.items()))
    original, _ = _saved(db, who, uid, 1)
    origin = memory_events.lookup(db, who, uid, 1)
    _require(original["status"] == "draft" and origin and origin["action"] == "create"
             and origin["status"] == "draft" and origin["scope"] == "private")
    batch = origin["id"]
    continuing = before["status"] == "active"
    partial = action == "partial"
    _require(not continuing or action in ("partial", "accept"))
    _require(vote["action"] == ("accept" if partial else action))
    _require(result["outcome"] == ("partial" if continuing else action) and result["revision"] == rev+1)
    target, version = vote["target"]
    linked = action in ("duplicate", "replace", "merge", "supplement")
    _require(result["related_id"] == target and target != uid)
    if linked:
        _require(target and version > 0 and result["related_revision"] == version + int(action != "duplicate"))
        prior, _ = _saved(db, who, target, version)
        _require(prior["status"] == "active")
        if action == "replace":
            _check(db, who, prior, "archived", "archive", batch, link=uid)
        elif action == "duplicate":
            _check(db, who, prior, "active", None, batch)
        else:
            _check(db, who, prior, "active", "merge", batch, body=prior["body"] + "\n" + before["body"])
    else:
        _require((target, version, result["related_revision"]) == ("", 0, 0))

    if action in ("accept", "partial", "replace"):
        body = vote["body"]
        update = vote.get("update", "")
        _require(not update or (continuing and action == "accept"))
        _require(body and body == review_clauses.reconstruct(original["body"], vote["supported"], update=update))
        _require(bool(vote["gaps"]) == partial and (body != original["body"]) == (partial or bool(update)))
        changes = dict(body=body, title=body.splitlines()[0][:80]) if continuing or partial else {}
        event = {"draft": "confirm", "archived": "restore", "active": "merge"}[before["status"]]
        _check(db, who, before, "active", event, batch, **changes)
    else:
        _check(db, who, before, "archived", "reject" if action == "reject" else "archive", batch, link=target)


def unchanged(db, who, note, vote):
    """A completed investigation can confirm the current partial without an edit."""
    before, _ = _saved(db, who, note["id"], note["revision"])
    _require(before["status"] == "active" and before["body"] == vote["body"])
    _check(db, who, before, "active", None, "")
