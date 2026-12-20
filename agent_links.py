"""Explicit, single-edge Studio actions. The caller owns the Store.db(True) transaction."""

import json

import agent_tools as tools
from memory import stamp


SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_links(
    job TEXT NOT NULL, slot INTEGER NOT NULL, note TEXT NOT NULL, revision INTEGER NOT NULL,
    target TEXT NOT NULL, target_revision INTEGER NOT NULL, applied TEXT NOT NULL,
    reverted TEXT, PRIMARY KEY(job,slot)
);
CREATE TRIGGER IF NOT EXISTS agent_links_cleanup AFTER DELETE ON agent_jobs
BEGIN
    DELETE FROM agent_links WHERE job=OLD.id;
END;
"""


def _require(condition):
    if not condition:
        raise tools.Obsolete


def _current(db, identity, job):
    row = db.execute(
        "SELECT state,refs,result FROM agent_jobs WHERE project=? AND owner=? AND id=?",
        (*identity, job["id"]),
    ).fetchone()
    return row and all(row[k] == job[k] for k in ("state", "refs", "result"))


def _ref(pair):
    _require(isinstance(pair, list) and len(pair) == 2)
    uid, rev = pair
    _require(isinstance(uid, str) and type(rev) is int and 0 < rev < 2**63)
    return uid, rev


def _pair(db, identity, job, slot, previous):
    """Resolve only the requested finding, never IDs or revisions supplied by the UI."""
    _require(job["state"] == "ready" and type(slot) is int and 0 <= slot < 16)
    try:
        refs = json.loads(job["refs"])
        findings = json.loads(job["result"])["findings"]
        _require(isinstance(refs, list) and isinstance(findings, list))
        item = findings[slot]
        _require(item["rule"] == "related" and item["op"] == "inspect")
        pos = item["source"]
        _require(type(pos) is int and 1 <= pos <= len(refs))
        uid, revision = _ref(refs[pos - 1])
        target, target_rev = _ref(item["target"])
        _require(uid != target)
        if previous is not None:
            _require(previous["reverted"] is None and previous["note"] == uid
                     and previous["revision"] == revision + 1 and previous["target"] == target
                     and previous["target_revision"] == target_rev)
            revision = previous["revision"]
        source, other = tools.load(db, identity, [(uid, revision), (target, target_rev)])
        _require(source["status"] == other["status"] == "active")
        _require(tools.group(source["record"]) == tools.group(other["record"]))
        _require(not tools._sensitive(source) and not tools._sensitive(other))
        row = db.execute("SELECT * FROM notes WHERE id=?", (uid,)).fetchone()
        related = json.loads(row["related"])
        reverse = json.loads(db.execute("SELECT related FROM notes WHERE id=?", (target,)).fetchone()[0])
        _require(isinstance(related, list) and isinstance(reverse, list) and uid not in reverse)
        _require(all(isinstance(i, str) for i in related) and len(set(related)) == len(related))
        if previous is None:
            _require(target not in related and len(related) < 20)
        else:
            _require(related and related[-1] == target)
        return dict(row), source["record"], related, target, target_rev
    except (KeyError, IndexError, TypeError, ValueError, OverflowError):
        raise tools.Obsolete from None


def _change(db, store, actor, job, slot, reverting):
    from agent_queue import authorized

    identity = actor["project"], actor["user"]
    _require(db.in_transaction and actor["access"] == "studio" and actor["private"])
    _require(authorized(db, identity, actor["id"]) and _current(db, identity, job))
    _require(type(slot) is int and 0 <= slot < 16)
    key = job["id"], slot
    previous = db.execute("SELECT * FROM agent_links WHERE job=? AND slot=?", key).fetchone()
    _require((previous is not None) == reverting)
    note, record, related, target, target_rev = _pair(db, identity, job, slot, previous)
    # Copy the exact stored fields, including origin, client, idem and pre-existing edges.
    # A new revision also updates FTS, vectors and the revision-bound dossier.
    now = stamp()
    note.update(related=json.dumps(related[:-1] if reverting else related + [target]),
                revision=note["revision"] + 1, updated=now)
    store._write_revision(db, actor, note, record)
    if reverting:
        db.execute("UPDATE agent_links SET reverted=? WHERE job=? AND slot=?", (now, *key))
    else:
        db.execute(
            """INSERT INTO agent_links(job,slot,note,revision,target,target_revision,applied)
               VALUES(?,?,?,?,?,?,?)""",
            (*key, note["id"], note["revision"], target, target_rev, now),
        )


def linkable(db, identity, job, slot):
    if db.execute("SELECT 1 FROM agent_links WHERE job=? AND slot=?", (job["id"], slot)).fetchone():
        return False
    try:
        _pair(db, identity, job, slot, None)
        return True
    except tools.Obsolete:
        return False


def link(db, store, actor, job, slot):
    _change(db, store, actor, job, slot, False)


def undo(db, store, actor, job, slot):
    _change(db, store, actor, job, slot, True)


def changes(db, identity, job):
    """Keep undo discoverable even when the original selection now reads as stale."""
    if not _current(db, identity, job):
        return []
    result = []
    for row in db.execute("SELECT * FROM agent_links WHERE job=? ORDER BY slot", (job["id"],)):
        try:
            _pair(db, identity, job, row["slot"], row)
            reversible = True
        except tools.Obsolete:
            reversible = False
        item = {k: row[k] for k in ("slot", "note", "revision", "target", "applied", "reverted")}
        if row["reverted"] is not None:
            item["revision"] += 1
        result.append(dict(item, can_undo=reversible))
    return result
