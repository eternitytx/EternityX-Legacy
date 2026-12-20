"""Opt-in for a fixed set of owner-verified, previously migrated formal revisions.

This reads source *receipts* for active notes only. Neither a historical document,
a client label, nor a matching project name can establish an eligible source.
"""

import hashlib

SCHEMA = """
CREATE TABLE IF NOT EXISTS automation_existing(
    project TEXT NOT NULL, owner TEXT NOT NULL, note TEXT NOT NULL,
    generation INTEGER NOT NULL, fingerprint TEXT NOT NULL,
    PRIMARY KEY(project,owner,note)
);
CREATE TRIGGER IF NOT EXISTS automation_existing_removed AFTER DELETE ON members BEGIN
    DELETE FROM automation_existing WHERE project=OLD.project AND owner=OLD.user;
END;
CREATE TRIGGER IF NOT EXISTS automation_existing_restrict AFTER INSERT ON agent_private BEGIN
    DELETE FROM automation_existing WHERE project=NEW.project AND owner=NEW.owner AND note=NEW.note;
END;
CREATE TRIGGER IF NOT EXISTS automation_existing_unlink AFTER DELETE ON sources BEGIN
    DELETE FROM automation_existing WHERE note=OLD.note_id AND project=OLD.project AND owner=OLD.owner;
END;
CREATE TRIGGER IF NOT EXISTS automation_existing_revise AFTER UPDATE ON sources BEGIN
    DELETE FROM automation_existing WHERE note=OLD.note_id AND project=OLD.project AND owner=OLD.owner;
END;
"""

# Resolve each note using the existing note index. SQLite otherwise scans
# every source in the space for each note on fresh or unanalyzed databases.
# Verify an unambiguous formal receipt and its exact original revision. A later
# edit, including an edit that copies the same text, needs its own authorization.
_VERIFIED = """
SELECT n.id,n.revision,s.id,s.source_hash,r.record
FROM notes n
JOIN sources s INDEXED BY lib_notes ON s.note_id=n.id AND s.owner=n.owner AND s.project=n.project
JOIN revisions r ON r.note=n.id AND r.revision=n.revision
JOIN members m ON m.project=n.project AND m.user=n.owner
WHERE n.project=? AND n.owner=? AND n.scope='private' AND n.status='active'
  AND s.lane='memory' AND s.scope='private' AND s.flags='[]' AND s.canonical=''
  AND n.title=s.title AND n.updated=s.modified AND n.created=s.modified AND n.revision=1
  AND n.idem IS NULL AND n.related='[]' AND s.body='' AND length(s.key_id)>=16
  AND length(s.source_hash)=64 AND s.source_hash NOT GLOB '*[^0-9a-f]*'
  AND length(n.origin)>16 AND substr(n.origin,-16)=substr(s.key_id,1,16)
  AND r.actor=n.client AND json_valid(r.record)
  AND json_extract(r.record,'$.id')=n.id AND json_extract(r.record,'$.revision')=n.revision
  AND json_extract(r.record,'$.scope')=n.scope AND json_extract(r.record,'$.status')=n.status
  AND json_extract(r.record,'$.owner')=n.owner AND json_extract(r.record,'$.project')=n.project
  AND json_extract(r.record,'$.title')=n.title AND json_extract(r.record,'$.body')=n.body
  AND json_extract(r.record,'$.updated')=n.updated AND json_extract(r.record,'$.kind')=n.kind
  AND json_extract(r.record,'$.origin')=n.origin
  AND NOT EXISTS(SELECT 1 FROM sources s2 WHERE s2.note_id=n.id AND s2.lane='memory' AND s2.id<>s.id)
  AND NOT EXISTS(SELECT 1 FROM agent_private p WHERE p.note=n.id AND p.owner=n.owner AND p.project=n.project)
  AND NOT EXISTS(SELECT 1 FROM memory_events e WHERE e.note=n.id AND e.source<>'historical')
"""


def verified(db, who, uid=None):
    extra = " AND n.id=?" if uid else ""
    args = (*who, uid) if uid else who
    return {
        row[0]: hashlib.sha256(repr(tuple(row)).encode()).hexdigest()
        for row in db.execute(_VERIFIED + extra + " ORDER BY n.id", args)
    }


def approved(db, who, version):
    return dict(db.execute(
        "SELECT note,fingerprint FROM automation_existing WHERE project=? AND owner=? AND generation=?",
        (*who, version),
    ))


def report(db, who, version):
    eligible = verified(db, who)
    active = approved(db, who, version)
    return dict(eligible=len(eligible),
                authorized=sum(active.get(k) == v for k, v in eligible.items()))


def bind(db, who, version, rows):
    db.execute("DELETE FROM automation_existing WHERE project=? AND owner=?", who)
    db.executemany("INSERT INTO automation_existing VALUES(?,?,?,?,?)",
                   [(*who, uid, version, fp) for uid, fp in rows.items()])


def allowed(db, who, event, version):
    import memory_events

    if (event["source"] != "historical" or event["action"] != "historical"
            or event["client"] or event["source_event"] or not memory_events.current(db, who, event)):
        return False
    uid = event["note"]
    grant = db.execute(
        """SELECT fingerprint FROM automation_existing WHERE project=? AND owner=? AND note=?
           AND generation=?""", (*who, uid, version),
    ).fetchone()
    return bool(grant and grant[0] == verified(db, who, uid).get(uid))
