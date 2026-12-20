"""Read-only pages of current, owner-private catalog references."""

import json

import automation_policy
import managed_evidence
import memory_events


_BUCKETS = frozenset(("project", "preference", "decision", "experience", "entity", "event", "fact", "review"))


def page(db, who, *, bucket="", offset=0, limit=30, queue=None):
    """Page the index, then revalidate each reference within the caller's local scan."""
    if bucket not in _BUCKETS and bucket not in ("", "excluded", "astra"):
        raise ValueError("无效的分类")
    if type(offset) is not int or offset < 0 or type(limit) is not int or limit < 1:
        raise ValueError("无效的分页参数")
    result = dict(items=[], more=False, offset=offset)
    policy = automation_policy.record(db, who)
    if (not policy or policy["mode"] not in ("local", "managed")
            or not automation_policy.allows(db, who, "maintain")):
        return result

    excluded = bucket == "excluded"
    category = "" if excluded else bucket
    import auto_catalog
    entries = auto_catalog.projected(db, who, queue) if queue and not excluded else {}
    rows = db.execute("""
        WITH view AS (SELECT note,revision,event,updated,
            CASE WHEN bucket='' AND note IN (SELECT value FROM json_each(?)) THEN 'astra' ELSE bucket END bucket
            FROM catalog_entries WHERE project=? AND owner=? AND generation=?)
        SELECT c.* FROM view c
        WHERE (c.bucket<>'' OR ?)
          AND (?='' OR c.bucket=?)
          AND EXISTS (SELECT 1 FROM catalog_exclusions x
                      WHERE x.project=? AND x.owner=?
                        AND x.note=c.note AND x.revision=c.revision)=?
        ORDER BY c.updated DESC,c.note ASC,c.revision DESC
        LIMIT ? OFFSET ?
    """, (json.dumps(list(entries)), *who, policy["generation"], excluded, category, category,
          *who, excluded, limit + 1, offset)).fetchall()
    if not rows:
        return result

    # Stale or rejected candidates still consume their page position.
    result["more"] = len(rows) > limit
    hints = managed_evidence.weights(db, who)
    for row in rows[:limit]:
        event = memory_events.lookup(db, who, row["note"], row["revision"])
        if not event or event["id"] != row["event"] or not memory_events.current(db, who, event):
            continue
        added = entries.get(row["note"])
        if added and added["event"] == row["event"] and row["bucket"] == "astra":
            live = dict(bucket="astra", topic="", reason="Astra 已核对原文段落，仅供本人整理")
        elif row["bucket"]:
            live = auto_catalog.resolve(db, who, event, hints)
        else:
            live = auto_catalog.display_label(db, who, event, hints, row["bucket"])
        if queue and not live and excluded and auto_catalog.private_exclusion(db, who, event):
            live = dict(bucket="astra", topic="", reason="已移出，恢复后重新核验")
        if not live or live["bucket"] not in _BUCKETS | {"astra"} or (category and live["bucket"] != category):
            continue
        result["items"].append(dict(
            id=event["note"], revision=event["revision"], bucket=live["bucket"],
            topic=live["topic"] if live["bucket"] == "project" else "",
            reason=live["reason"], updated=row["updated"], excluded=excluded,
            **({"paths":added["paths"]} if added else {}),
        ))
    return result
