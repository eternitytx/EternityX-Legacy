"""Read-only projection of live curator links into private project views."""

from contextlib import contextmanager
from contextvars import ContextVar
import json

import automatic
from file_guard import local_scan
import project_evidence
import project_handover


# snapshot() calls discovery.groups() without forwarding its topic. Carry only
# the selection through that synchronous call, never cards, credentials or DBs.
_selection = ContextVar("curator_project_selection", default=None)


@contextmanager
def reading(topic=None):
    token = _selection.set((topic,))
    try:
        yield
    finally:
        _selection.reset(token)


def requested():
    return _selection.get() is not None


def merge(db, who, scope, groups, rows, formal):
    selection = _selection.get()
    if selection is None or not project_evidence.has_table(db, "curator_plans"):
        return
    topic, = selection
    sql = """SELECT 1 FROM curator_plans WHERE project=? AND owner=?
             AND json_extract(plan,'$.project.state')='linked'"""
    if topic is not None:
        sql += " AND json_extract(plan,'$.project.name')=?"
    if not db.execute(sql + " LIMIT 1", who if topic is None else (*who, topic)).fetchone():
        return
    import curator

    materialized = getattr(curator, "materialized", None)
    if not materialized:
        return
    with local_scan():
        cards, plans = materialized(db, who)
        selected = {}
        for uid, data in plans.items():
            project = data.get("project")
            card = cards.get(uid)
            if (not card or card["metadata"] or card["record"] or not project
                    or project["state"] != "linked" or (topic is not None and project["name"] != topic)):
                continue
            if any(ref not in cards or cards[ref]["metadata"] or cards[ref]["branch"] != card["branch"]
                   for ref in project["supports"]):
                continue
            selected[uid] = project
        if not selected:
            return
        gate, clause, args, _ = scope
        # No legacy index row is needed. Existing decisions and formal records
        # always win, including explicit rejections of an earlier revision.
        sql = """SELECT n.* FROM notes n WHERE n.id IN (SELECT value FROM json_each(?))
            AND NOT EXISTS (SELECT 1 FROM discovery_index d WHERE d.note=n.id AND d.decision<>'')
            AND NOT EXISTS (SELECT 1 FROM project_records p WHERE p.note=n.id AND p.revision=n.revision)
            AND """ + clause + " ORDER BY n.updated DESC,n.id"
        current = {}
        for row in db.execute(sql, (json.dumps(list(selected)), *args)):
            uid = row["id"]
            card = cards[uid]
            if (row["revision"] != card["revision"] or project_evidence.branch_of(row) != card["branch"]
                    or not automatic.may_inject(row, None) or gate._disputed(row, {})
                    or automatic._TENTATIVE.search(row["title"] + "\n" + row["body"])):
                continue
            current[uid] = row

    by_name = {g["topic"]: g for g in groups}
    existing = {link["id"]: (g["topic"], link) for g in groups for link in g["links"]}
    affected = set()
    for uid, row in current.items():
        project = selected[uid]
        name = project["name"]
        previous = existing.get(uid)
        if previous:
            old, link = previous
            if (old != name or link["state"] != "pending" or link["direct"]
                    or link.get("conflict") or link["binding"]):
                continue
        else:
            if name not in by_name:
                by_name[name] = dict(topic=name, links=[], active=0)
                groups.append(by_name[name])
            link = dict(id=uid, revision=row["revision"], title=row["title"], updated=row["updated"],
                        client=row["client"], branch=cards[uid]["branch"], direct="", alias="",
                        binding="", support=None)
            by_name[name]["links"].append(link)
        link.update(state="auto", derived=True, facet="背景与资料", reason=project["reason"])
        rows[uid] = row
        affected.add(name)

    for name in affected:
        group = by_name[name]
        links = group["links"]
        links.sort(key=lambda item: item["updated"], reverse=True)
        project_handover.screen_links([rows[item["id"]] for item in links], links, formal, topic=name)
        group["active"] = sum(item["branch"] == "" and item["state"] in ("auto", "accept")
                              for item in links)
