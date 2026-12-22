"""Clear one private note's body in the caller's authorized write transaction."""
from memory import stamp
from ranking import require_reader


def clear_body(store, db, actor, uid, revision, *, confirmed):
    """Caller owns preview, confirmation and transaction. Never touch external copies."""
    if confirmed is not True or not db.in_transaction or type(revision) is not int or revision < 1:
        raise ValueError("需要确认当前修订")
    if (not actor.get("id") or actor.get("network") or actor.get("access") != "studio"
            or not actor.get("private") or actor.get("client") == "Studio Picture Review"):
        raise PermissionError("需要本人管理授权")
    require_reader(db, actor)
    row = db.execute("""SELECT * FROM notes WHERE id=? AND project=? AND owner=? AND revision=?
                        AND status='active' AND scope='private'""",
                     (uid, actor["project"], actor["user"], revision)).fetchone()
    if not row:
        raise PermissionError("当前记录已变化")
    note = dict(row)
    db.execute("PRAGMA main.secure_delete=ON")
    db.execute("PRAGMA indexdb.secure_delete=ON")
    changed = db.execute("""UPDATE revisions SET record=json_set(record,'$.body','')
        WHERE note=? AND json_extract(record,'$.id')=? AND json_extract(record,'$.owner')=?
        AND json_extract(record,'$.project')=?""", (uid, uid, note["owner"], note["project"]))
    if not changed.rowcount or db.execute("""SELECT 1 FROM revisions WHERE note=?
            AND json_extract(record,'$.body') IS NOT '' LIMIT 1""", (uid,)).fetchone():
        raise ValueError("无法核对历史修订")
    note.update(body="", status="archived", revision=revision + 1, updated=stamp())
    store._write_revision(db, actor, note, None)
    return dict(id=uid, revision=note["revision"], cleared=True)
