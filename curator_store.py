"""Owner-local plan snapshots. Install after the queue and catalog schemas.

An epoch is a revision of the inputs, never a permission. Keep its high-water
mark across departure, rejoining and pause. Plans contain only caller-supplied
structured decisions; the reader still revalidates every linked reference.
"""
from collections import Counter
import sqlite3
import time


SCHEMA = """
CREATE TABLE IF NOT EXISTS curator_plans(
    project TEXT NOT NULL, owner TEXT NOT NULL, note TEXT NOT NULL,
    revision INTEGER NOT NULL, generation INTEGER NOT NULL, event TEXT NOT NULL,
    updated INTEGER NOT NULL, plan TEXT NOT NULL,
    PRIMARY KEY(project,owner,note,revision),
    CHECK(CASE WHEN json_valid(plan) THEN json_type(plan) IN ('object','array') ELSE 0 END)
);
CREATE INDEX IF NOT EXISTS curator_event ON curator_plans(event);
CREATE TABLE IF NOT EXISTS curator_dirty(
    project TEXT NOT NULL, owner TEXT NOT NULL, epoch INTEGER NOT NULL CHECK(typeof(epoch)='integer'),
    PRIMARY KEY(project,owner)
);
"""


def _trigger(table, action, ref, *, when="1", remove=None, user="owner", timing="AFTER", suffix=""):
    scope = f"project={ref}.project AND owner={ref}.{user}"
    cleanup = "" if remove is None else f"DELETE FROM curator_plans WHERE {scope} AND ({remove});"
    return f"""
    CREATE TRIGGER IF NOT EXISTS curator_{table}_{action}_{ref}{suffix} {timing} {action} ON {table}
    WHEN {when} BEGIN
        {cleanup}
        INSERT INTO curator_dirty VALUES({ref}.project,{ref}.{user},1)
        ON CONFLICT(project,owner) DO UPDATE SET epoch=epoch+1;
    END;
    """


def _changed(fields):
    return " OR ".join(f"OLD.{key} IS NOT NEW.{key}" for key in fields.split())


# catalog_worker refreshes with INSERT OR REPLACE. Compare while OLD still
# exists. Changing only the daily updated timestamp has no semantic effect.
_FIELDS = "project owner note revision generation event bucket topic reason"
_SAME = " AND ".join(f"c.{key} IS NEW.{key}" for key in _FIELDS.split())
SCHEMA += _trigger("catalog_entries", "INSERT", "NEW", timing="BEFORE",
                   when=f"NOT EXISTS(SELECT 1 FROM catalog_entries c WHERE {_SAME})", remove="note=NEW.note")
SCHEMA += _trigger("catalog_entries", "UPDATE", "OLD", when=_changed(_FIELDS), remove="note=OLD.note")
SCHEMA += _trigger("catalog_entries", "UPDATE", "NEW", when=_changed("project owner"))
SCHEMA += _trigger("catalog_entries", "DELETE", "OLD", remove="note=OLD.note")

for _action, _ref in (("INSERT", "NEW"), ("DELETE", "OLD"), ("UPDATE", "OLD")):
    _update = _action == "UPDATE"
    for _table, _user, _fields in (
        ("members", "user", "project user role"),
        ("automation_modes", "owner", "project owner mode generation sources"),
    ):
        SCHEMA += _trigger(_table, _action, _ref, user=_user, remove="1",
                           when=_changed(_fields) if _update else "1")
    for _table, _fields in (
        ("discovery_index", "note revision topic strength decision"),
        ("catalog_exclusions", "note revision"),
        ("agent_private", "note"),
        ("managed_support", "note revision binding"),
        ("automation_existing", "note generation fingerprint"),
        ("evolution_life", "note revision policy"),
        ("atlas_entries", "note revision path boundary"),
    ):
        SCHEMA += _trigger(_table, _action, _ref, remove=f"note={_ref}.note",
                           when=_changed(_fields) if _update else "1")
    SCHEMA += _trigger("atlas_labels", _action, _ref,
                       when=_changed("locked") if _update else f"{_ref}.locked=1",
                       remove=f"""note IN (SELECT a.note FROM atlas_entries a,json_each(a.path) part
                           WHERE a.project={_ref}.project AND a.owner={_ref}.owner
                           AND json_extract(part.value,'$[0]')={_ref}.node)""")
    # A transport transition is not a catalog change. Rebuilding the full
    # curator after each daily request would compete with the foreground.
    _decision = f"{_ref}.trigger<>'daily' OR {_ref}.state IN ('accepted','rejected','undone')"
    if _update:
        _decision = f"({_decision} OR NEW.state IN ('accepted','rejected','undone')) AND ({_changed('state findings')})"
    SCHEMA += f"DROP TRIGGER IF EXISTS curator_managed_tasks_{_action}_{_ref};\n"
    SCHEMA += _trigger("managed_tasks", _action, _ref, when=_decision, suffix="_v2",
                       remove=f"event IN (SELECT event FROM managed_refs WHERE job={_ref}.job)")
    SCHEMA += _trigger("evolution_events", _action, _ref, when=f"{_ref}.op='resolve'",
                       remove=f"note IN ({_ref}.note,{_ref}.peer)")

# A conflict can suppress either endpoint even if its catalog bucket stays
# unchanged. A space epoch invalidates plans relying on either as support.
for _action, _ref in (("INSERT", "NEW"), ("DELETE", "OLD"), ("UPDATE", "OLD"), ("UPDATE", "NEW")):
    _when = f"{_ref}.kind='conflict'"
    if _action == "UPDATE":
        _when += " AND (" + _changed("project owner source source_revision target target_revision kind") + ")"
    SCHEMA += _trigger("evolution_edges", _action, _ref, when=_when,
                       remove=f"note IN ({_ref}.source,{_ref}.target)")

# Pairing revocations commit this fence in the same transaction, even for
# same-second re-pairing. An unrelated client's plans remain intact.
for _action in ("INSERT", "UPDATE"):
    SCHEMA += f"""
    CREATE TRIGGER IF NOT EXISTS curator_fence_{_action} AFTER {_action} ON memory_learning_fence BEGIN
        DELETE FROM curator_plans WHERE event IN (
            SELECT id FROM memory_events WHERE source='learning' AND client=NEW.client AND seq<=NEW.max_seq);
        INSERT INTO curator_dirty(project,owner,epoch)
            SELECT DISTINCT project,owner,1 FROM memory_events
            WHERE source='learning' AND client=NEW.client AND seq<=NEW.max_seq
            ON CONFLICT(project,owner) DO UPDATE SET epoch=epoch+1;
    END;
    """

for _action in ("DELETE", "UPDATE"):
    SCHEMA += f"""
    CREATE TRIGGER IF NOT EXISTS curator_capture_{_action} AFTER {_action} ON managed_capture BEGIN
        DELETE FROM curator_plans WHERE event IN (
            SELECT id FROM memory_events WHERE source='learning' AND source_event=OLD.event);
        INSERT INTO curator_dirty(project,owner,epoch)
            SELECT project,owner,1 FROM learn_events WHERE id=OLD.event
            ON CONFLICT(project,owner) DO UPDATE SET epoch=epoch+1;
    END;
    """

for _table in ("learn_history", "learn_events"):
    for _action in ("DELETE", "UPDATE"):
        SCHEMA += _trigger(_table, _action, "OLD", when="OLD.note IS NOT NULL AND OLD.note<>''",
                           remove="note=OLD.note")


def directories(plans) -> list[dict]:
    """Count distinct notes per prefix, only after live checks of all supports."""
    counts = Counter()
    for plan in plans.values():
        paths = plan.get("paths", [])
        if not isinstance(paths, list):
            continue
        seen = set()
        for path in paths:
            if not isinstance(path, list) or not all(isinstance(s, str) and s.strip() for s in path):
                continue
            for depth in range(1, len(path) + 1):
                seen.add(tuple(path[:depth]))
        counts.update(seen)
    return [dict(path=list(path), count=counts[path]) for path in sorted(counts)]


def epoch(db, who):
    row = db.execute("SELECT epoch FROM curator_dirty WHERE project=? AND owner=?", who).fetchone()
    return row[0] if row else 0


# Use the current catalog anchor only. Do not select titles, bodies or evidence.
_INSERT = """
INSERT INTO curator_plans(project,owner,note,revision,generation,event,updated,plan)
SELECT c.project,c.owner,c.note,c.revision,c.generation,c.event,?,?
FROM catalog_entries c
JOIN notes n ON n.id=c.note AND n.revision=c.revision AND n.project=c.project AND n.owner=c.owner
JOIN memory_events e ON e.id=c.event AND e.note=c.note AND e.revision=c.revision
    AND e.project=c.project AND e.owner=c.owner AND e.scope=n.scope AND e.status=n.status
WHERE c.project=? AND c.owner=? AND c.note=? AND c.revision=? AND c.generation=? AND c.event=?
    AND (c.bucket<>'' OR (e.source='historical' AND json_extract(CASE WHEN json_valid(?2) THEN ?2 ELSE '{}' END, '$.metadata')=1))
    AND n.status='active' AND n.scope='private'
    AND NOT EXISTS (SELECT 1 FROM json_tree(CASE WHEN json_valid(?) THEN ? ELSE '{}' END)
                    WHERE lower(key) IN ('body','title','raw','original','snippet','excerpt','quote','prompt'))
    AND NOT EXISTS (SELECT 1 FROM catalog_exclusions x WHERE x.project=c.project AND x.owner=c.owner
                    AND x.note=c.note AND x.revision=c.revision)
    AND NOT EXISTS (SELECT 1 FROM agent_private p WHERE p.project=c.project AND p.owner=c.owner AND p.note=c.note)
    AND NOT EXISTS (SELECT 1 FROM evolution_life l WHERE l.project=c.project AND l.owner=c.owner
                    AND l.note=c.note AND l.revision=c.revision AND (json_extract(l.policy,'$.manual')
                    OR json_extract(l.policy,'$.hold') OR json_extract(l.policy,'$.layer')='L0'))
    AND NOT EXISTS (SELECT 1 FROM atlas_entries a JOIN json_each(a.path) part
                    JOIN atlas_labels l ON l.project=a.project AND l.owner=a.owner AND l.locked=1
                        AND l.node=json_extract(part.value,'$[0]')
                    WHERE a.project=c.project AND a.owner=c.owner AND a.note=c.note AND a.revision=c.revision)
    AND NOT EXISTS (SELECT 1 FROM memory_learning_fence f
                    WHERE e.source='learning' AND f.client=e.client AND f.max_seq>=e.seq)
"""


def publish(db, who, generation, expected_epoch, rows):
    """Compare and swap in the caller's transaction, including an empty replacement."""
    if not db.in_transaction:
        raise ValueError("发布整理计划需要写事务")
    if (type(generation) is not int or type(expected_epoch) is not int or not isinstance(rows, list)
            or epoch(db, who) != expected_epoch or not db.execute("""
                SELECT 1 FROM automation_modes a JOIN members m ON m.project=a.project AND m.user=a.owner
                WHERE a.project=? AND a.owner=? AND a.generation=? AND a.mode IN ('local','managed')
            """, (*who, generation)).fetchone()):
        return False
    now = int(time.time())
    params = []
    for row in rows:
        if (not isinstance(row, dict) or type(row.get("revision")) is not int
                or any(type(row.get(k)) is not str for k in ("note", "event", "plan"))):
            return False
        params.append((now, row["plan"], *who, row["note"], row["revision"], generation, row["event"], row["plan"], row["plan"]))

    db.execute("SAVEPOINT curator_publish")
    try:
        db.execute("DELETE FROM curator_plans WHERE project=? AND owner=?", who)
        if params and db.executemany(_INSERT, params).rowcount != len(params):
            db.execute("ROLLBACK TO curator_publish")
            return False
        return True
    except sqlite3.IntegrityError:
        db.execute("ROLLBACK TO curator_publish")
        return False
    except BaseException:
        db.execute("ROLLBACK TO curator_publish")
        raise
    finally:
        db.execute("RELEASE curator_publish")
