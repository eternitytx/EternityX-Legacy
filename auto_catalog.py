"""Owner-private, versioned filing. No content writes, cross-space grants or inference calls."""

import json
import re

import agent_tools
import automation_policy as policy
import evolution
import keeper_state
import learn_store
import managed_evidence
import memory_events

BUCKETS = ("project", "preference", "decision", "experience", "entity", "event", "fact", "review")

# Manual exclusions survive pausing and rebuilding the index. A new revision
# requires a new decision. Index rows are disposable, never a permission.
SCHEMA = """
-- Mark only previously filtered historical references for a one-time, local
-- metadata pass. No retry of a model job, no change to an owner exclusion.
DELETE FROM catalog_entries WHERE bucket='' AND NOT EXISTS (
    SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='catalog_history_revoke'
) AND event IN (SELECT id FROM memory_events WHERE source='historical');
CREATE TRIGGER IF NOT EXISTS catalog_history_revoke AFTER DELETE ON automation_existing BEGIN
    DELETE FROM catalog_entries WHERE project=OLD.project AND owner=OLD.owner AND note=OLD.note;
END;
CREATE TABLE IF NOT EXISTS catalog_exclusions(
    project TEXT NOT NULL, owner TEXT NOT NULL, note TEXT NOT NULL, revision INTEGER NOT NULL,
    PRIMARY KEY(project,owner,note,revision)
);
CREATE TRIGGER IF NOT EXISTS catalog_exclusions_departure AFTER DELETE ON members BEGIN
    DELETE FROM catalog_exclusions WHERE project=OLD.project AND owner=OLD.user;
END;
CREATE TRIGGER IF NOT EXISTS catalog_exclusions_revision AFTER UPDATE OF revision,owner,project ON notes
WHEN NEW.revision<>OLD.revision OR NEW.owner<>OLD.owner OR NEW.project<>OLD.project BEGIN
    DELETE FROM catalog_exclusions WHERE note=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS catalog_exclusions_delete AFTER DELETE ON notes BEGIN
    DELETE FROM catalog_exclusions WHERE note=OLD.id;
END;

-- Daily comparisons consume the existing catalog proof. A reservation and
-- its private suggestion must not invalidate their own input. Review decisions
-- and all other changes still invalidate the affected entries.
SAVEPOINT catalog_daily_v2;
DROP TRIGGER IF EXISTS catalog_revisit_decision;
DROP TRIGGER IF EXISTS catalog_revisit_evidence;
CREATE TRIGGER IF NOT EXISTS catalog_revisit_decision_v2 AFTER UPDATE OF state ON managed_tasks
WHEN NEW.state<>OLD.state AND (OLD.trigger<>'daily' OR OLD.state='accepted'
      OR NEW.state IN ('accepted','rejected','undone')) BEGIN
    DELETE FROM catalog_entries WHERE project=OLD.project AND owner=OLD.owner
       AND event IN (SELECT event FROM managed_refs WHERE job=OLD.job);
END;
CREATE TRIGGER IF NOT EXISTS catalog_revisit_evidence_v2 AFTER INSERT ON managed_refs
WHEN NOT EXISTS (SELECT 1 FROM managed_tasks WHERE job=NEW.job AND trigger='daily') BEGIN
    DELETE FROM catalog_entries WHERE note=NEW.note AND revision=NEW.revision;
END;
RELEASE catalog_daily_v2;
""" + "".join(
    f"""CREATE TRIGGER IF NOT EXISTS catalog_revisit_{table}_{action} AFTER {action} ON {table} BEGIN
        DELETE FROM catalog_entries WHERE note={ref}.note AND owner={ref}.owner AND project={ref}.project;
    END;"""
    for table in ("discovery_index", "agent_private")
    for action, ref in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD"))
)


def enabled(db, who):
    return policy.mode(db, who) in ("local", "managed") and policy.allows(db, who, "maintain")


def _historical_label(note):
    """A receipt's existing type can be indexed without treating its text as a user turn."""
    from adapters.recall import learning
    import agent_routing
    import automatic
    import catalog_classify

    if note["event"]["source"] != "historical" or note["kind"] not in catalog_classify._REASONS:
        return None
    # Differentiate an existing document (quotes, headings, excerpts) from
    # a live utterance. It can never nominate a project or create a new fact.
    raw = "\n".join((note["title"], note["body"], *(note["record"] or {}).values()))
    plain = learning._norm(raw)
    if (len(plain) > 8192 or any(not c.isprintable() and c != "\n" for c in plain)
            or learning.blocked(raw) or learning.blocked(plain) or learning._opted_out(raw)):
        return None
    veto = (learning._REFUSAL, learning._MIXED_REFUSAL, learning._LOCAL_BOUNDARY,
            learning._NO_TRANSFER, learning._PRIVATE, learning._PRIVILEGED,
            agent_routing._DANGER, automatic._OVERRIDE)
    if any(check.search(t) for t in (plain, re.sub(r"\s+", "", plain)) for check in veto):
        return None
    return dict(bucket=note["kind"], topic="", reason="沿用已授权历史记录的原分类，仅在本地建立索引")


def resolve(db, who, event, hints):
    """Used at both indexing and display time. Never trust a stored routing label."""
    import catalog_classify
    import catalog_review
    import catalog_source

    if not event or not catalog_source.eligible(db, who, event):
        return None
    try:
        note = managed_evidence.source(db, who, event, hints)
    except agent_tools.Obsolete:
        return None
    if not evolution.reviewable(db, who, [note]):
        return None
    label = (catalog_classify.classify(note) if managed_evidence.cloud_safe(note)
             else _historical_label(note))
    if label is None:
        return None
    return catalog_review.disposition(db, who, note, hints=hints) or label


def projected(db, who, queue):
    if not queue:
        return {}
    import astra_knowledge
    return (astra_knowledge.current(db, who, queue) or {}).get("entries", {})


def overview(db, who, queue=None):
    """Only aggregate index progress here. Per-item evidence is checked on demand."""
    result = dict(enabled=enabled(db, who), total=0, processed=0, restricted=0, excluded=0,
                  counts=dict.fromkeys(BUCKETS, 0), updated=0)
    if not result["enabled"]:
        return result
    rows = db.execute("""
        SELECT CASE WHEN c.event IS NULL THEN 'pending' WHEN x.note IS NOT NULL THEN 'excluded'
                    WHEN c.bucket='' THEN 'restricted' ELSE c.bucket END category,
               count(*) n, coalesce(max(c.updated),0) latest
          FROM notes n LEFT JOIN catalog_entries c
            ON c.project=n.project AND c.owner=n.owner AND c.note=n.id AND c.revision=n.revision
            AND c.generation=?
          LEFT JOIN catalog_exclusions x ON x.project=n.project AND x.owner=n.owner
            AND x.note=n.id AND x.revision=n.revision
         WHERE n.project=? AND n.owner=? AND n.scope='private' AND n.status='active'
         GROUP BY category""", (policy.generation(db, who), *who))
    for key, count, latest in rows:
        result["total"] += count
        if key == "pending":
            continue
        result["processed"] += count
        result["updated"] = max(result["updated"], latest)
        if key in BUCKETS:
            result["counts"][key] += count
        else:
            result["excluded" if key == "excluded" else "restricted"] += count
    entries = projected(db, who, queue)
    if entries:
        # The original catalog remains authoritative. A private Studio
        # classification may fill an empty slot but never changes that row.
        count, = db.execute("""SELECT count(*) FROM catalog_entries c
            WHERE c.project=? AND c.owner=? AND c.generation=? AND c.bucket=''
            AND c.note IN (SELECT value FROM json_each(?))""",
            (*who, policy.generation(db,who), json.dumps(list(entries)))).fetchone()
        result["counts"]["astra"] = count
        result["restricted"] -= count
    return result


def display_label(db, who, event, hints, bucket):
    if bucket:
        return resolve(db, who, event, hints)
    import catalog_source
    import curator_source
    if (event["source"] == "historical" and hints.get(event["note"], 1) > 0
            and catalog_source.eligible(db, who, event)):
        # The excluded list shows only a reference to an owner-visible
        # version. Restore still requires a new full eligibility check.
        if db.execute("""SELECT 1 FROM catalog_exclusions WHERE project=? AND owner=?
                AND note=? AND revision=?""", (*who, event["note"], event["revision"])).fetchone():
            row = memory_events.read(db, who, event)
            if row and row["kind"] in BUCKETS:
                return dict(bucket=row["kind"], topic="", reason="已移出，恢复后重新核验")
        import history_index
        card = history_index.current(db, who, None, event, hints)
        if card:
            return dict(bucket=card["kind"], topic="", reason="历史资料仅供主题分类")
        card = curator_source._layout_only(db, who, event)
        if card:
            return dict(bucket=card["kind"], topic="", reason="仅依据可用标题归档")


def change(db, who, cmd, queue=None):
    """Only a Studio owner can exclude or restore the reviewed private revision."""
    if not enabled(db, who):
        raise PermissionError("当前空间未开启自动整理。")
    event = memory_events.lookup(db, who, cmd.note, cmd.revision)
    entry = event and db.execute("""
        SELECT bucket FROM catalog_entries WHERE project=? AND owner=? AND generation=? AND event=?
        AND note=? AND revision=?""",
        (*who, cmd.generation, event["id"], cmd.note, cmd.revision)
    ).fetchone()
    if not entry or cmd.generation != policy.generation(db, who):
        raise learn_store.Stale("来源或归库结果已变化，请刷新。")
    if (not display_label(db, who, event, managed_evidence.weights(db, who), entry[0])
            and not (cmd.op == "catalog_exclude" and
                     projected(db, who, queue).get(cmd.note, {}).get("event") == event["id"])
            and not private_exclusion(db, who, event)):
        raise learn_store.Stale("来源或归库结果已变化，请刷新。")
    exclude = cmd.op == "catalog_exclude"
    sql = ("INSERT OR IGNORE INTO catalog_exclusions VALUES(?,?,?,?)" if exclude else
           "DELETE FROM catalog_exclusions WHERE project=? AND owner=? AND note=? AND revision=?")
    if not db.execute(sql, (*who, cmd.note, cmd.revision)).rowcount:
        raise learn_store.Stale("该版本的归库状态已变化，请刷新。")
    keeper_state.record(db, who, "自动归库", "已移出当前版本" if exclude else "已恢复当前版本")


def private_exclusion(db, who, event):
    """Restoring one's own hold only reopens evaluation, never grants access."""
    return (event["source"] == "historical" and memory_events.current(db, who, event)
            and db.execute("""SELECT 1 FROM catalog_exclusions x WHERE x.project=? AND x.owner=?
                AND x.note=? AND x.revision=? AND NOT EXISTS (SELECT 1 FROM agent_private a
                 WHERE a.project=x.project AND a.owner=x.owner AND a.note=x.note)""",
                (*who,event["note"],event["revision"])).fetchone() is not None)
