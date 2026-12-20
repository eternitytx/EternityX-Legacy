"""Private read model over persisted revisions, event receipts and reviewed links.

Build once per read transaction. No cached text or shadow ACL, and no writes to
the dossier or discovery index. Only explicit note references bind entities.
"""
from collections import defaultdict
from hashlib import sha256
import json
import re

import automatic
import evolution
import project_activity
import project_sites
from file_guard import local_scan
import project_evidence as evidence
import review

_FIELDS = ("goal", "environment", "decisions", "progress", "blockers", "todos", "changes",
           "entities", "relations", "conflicts", "sites", "updates")
_STAGES = dict(proposed="todos", decided="decisions", implemented="progress",
               tested="progress", released="progress", accepted="progress")
# Whole clauses, with both endpoints explicitly referenced on the same revision.
_VERB = re.compile(r"(计划部署到|计划部署在|拟部署于|已部署在|已部署到|已部署于|部署于|部署在|"
                   r"拥有|已取代|已替代|取代|替代)")


def empty():
    return {k: [] for k in _FIELDS}


def _key(*parts):
    return sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def _entities(db, scope, ids, branch):
    if not ids:
        return {}
    gate, clause, args, _ = scope
    sql = """SELECT n.* FROM notes n WHERE n.kind='entity'
        AND n.id IN (SELECT value FROM json_each(?))
        AND NOT EXISTS (SELECT 1 FROM project_records r WHERE r.note=n.id AND r.revision=n.revision)
        AND NOT EXISTS (SELECT 1 FROM discovery_index d WHERE d.note=n.id AND d.decision='reject')
        AND """ + clause
    with local_scan():
        return {r["id"]: r for r in db.execute(sql, (json.dumps(sorted(ids)), *args))
                if evidence.branch_of(r) == branch and automatic.may_inject(r, None)
                and not automatic._TENTATIVE.search(r["title"] + "\n" + r["body"])
                and not gate._disputed(r, {})}


def _conflicts(entries, links, result):
    # The caller has already partitioned by exact topic and branch. Include
    # only eligible, current links, never rejected or pending suggestions.
    claims = defaultdict(dict)
    hidden = {row["id"] for row, _, disputed in entries if disputed}
    for row, record in [(r, rec) for r, rec, _ in entries] + [(r, {}) for r, _ in links]:
        stage = record.get("stage", "unknown")
        kind = row["kind"]
        if kind in ("experience", "event") and stage == "unknown":
            kind = "fact"
        for attr, value in evolution._claims(dict(body=row["body"], kind=kind, stage=stage)):
            claims[stage, attr][row["id"]] = (value, row)
    for attr, values in claims.items():
        if len({v for v, _ in values.values()}) < 2:
            continue
        # Suppress every participant (A, B, A), not only the first pair.
        hidden.update(values)
        prior, other = next(iter(values.values()))
        for value, row in values.values():
            if value != prior and len(result) < 24:
                result.append(dict(id=_key(other["id"], other["revision"], row["id"], row["revision"], attr),
                                   left=other["id"], right=row["id"], left_revision=other["revision"],
                                   right_revision=row["revision"], reason="同一属性存在不同取值，待核对"))
    return hidden


def _hidden_support(link, hidden):
    return any(ref["id"] in hidden for ref in link.get("anchors", [link["support"]]) if ref)


def screen_links(rows, links, formal_by_key, *, topic=None):
    """Also exclude disputed links from resume, context and cached brief signatures."""
    by_branch = defaultdict(list)
    for row, link in zip(rows, links):
        if (link["branch"] is not None and link["state"] != "reject"
                and (link["state"] in ("auto", "accept") or link["direct"])):
            by_branch[link["branch"]].append((row, link))
    for branch, selected in by_branch.items():
        hidden = _conflicts(formal_by_key.get((topic or rows[0]["topic"], branch), ()), selected, [])
        for row, link in selected:
            if row["id"] in hidden or _hidden_support(link, hidden):
                link.update(conflict=True, state="pending", direct="", alias="", reason="关联依据存在冲突，待核对")


def _typed(row, targets, meta):
    names = defaultdict(list)
    for target in targets:
        if target["kind"] == "entity":
            names[target["title"]].append(target)
    if row["kind"] == "entity":
        names[row["title"]].append(row)
    context = "\n".join((row["title"], row["body"], meta["evidence"]))
    if evidence._NEGATIVE.search(context) or re.search("假设|如果|据说|示例|曾经|原来|否定|否认|已迁离|已下线|已停用|不属实|已过期|[?？]", context):
        return
    for sentence in re.split(r"[。；;！!\n]", row["body"]):
        parts = _VERB.split(sentence.strip().rstrip("."))
        if len(parts) != 3 or len(sentence) > 240:
            continue
        left, verb, right = (p.strip() for p in parts)
        if len(names[left]) != 1 or len(names[right]) != 1 or left == right:
            continue
        if verb.startswith(("计划", "拟")):
            kind = "planned_on"
        elif (meta["stage"] == "proposed" or evidence._UNCERTAIN.search(context)
              or evidence._PENDING.search(context)):
            continue
        elif verb == "拥有":
            kind = "owns"
        elif "部署" in verb:
            kind = "deployed_on"
        else:
            kind = "supersedes"
        yield names[left][0], names[right][0], kind, sentence.strip()


def _explicit_deployment(row, meta, text):
    # _typed already required two uniquely referenced current entities. An
    # exact assertion is explicit wording, never a confirmation by the owner.
    return (not meta.get("pending")
            and row["kind"] in ("fact", "event", "decision", "experience")
            and row["body"].strip().rstrip("。；;！!") == text
            and _VERB.split(text)[1] in ("已部署在", "已部署到", "已部署于")
            and not re.search(r"假想|举例|描述|推演|模拟|设想|拟议|待审|偏好|规划|意向|草稿|"
                              r"摘要|概述|提要|推断|待核|转述|(?i:\bsummary\b)",
                              row["title"] + "\n" + meta["evidence"]))


def _relations(panel, row, targets, meta, impact):
    def add(source, target, kind, text):
        if impact is not None:
            if kind != "deployed_on" and not (kind == "planned_on" and target["id"] == impact):
                return
        elif len(panel["relations"]) >= 100:
            return
        explicit = kind == "deployed_on" and _explicit_deployment(row, meta, text)
        edge = dict(
            id=_key(row["id"], row["revision"], source["id"], source["revision"],
                    target["id"], target["revision"], kind),
            source=source["id"], target=target["id"], source_revision=source["revision"],
            target_revision=target["revision"], kind=kind, note=row["id"], revision=row["revision"],
            status="explicit" if kind == "related" or explicit else "inferred", evidence=text,
            occurred=meta["occurred"], branch=meta["branch"])
        if impact is None or target["id"] == impact:
            panel["relations"].append(edge)
        if impact is not None and explicit:
            panel.setdefault("_deployments", []).append(edge)
    # Losing one endpoint must not turn a prior name collision into a match.
    if len(targets) == len(json.loads(row["related"])):
        for source, target, kind, text in _typed(row, targets, meta):
            add(source, target, kind, text)
    for target in targets:
        add(row, target, "related", "当前修订明确关联")


_PHASES = {"proposed": "提议", "decided": "已决定", "implemented": "已实现",
           "tested": "已测试", "released": "已上线", "accepted": "已验收"}


def _previous(db, who, topic, branch, ids):
    """Compare only an adjacent private revision. Never put historical text in the panel."""
    if not ids:
        return {}
    import project_discovery

    rows = db.execute("""
        SELECT r.note, r.record, p.payload
        FROM json_each(?) ids JOIN notes n ON n.id=ids.value
        JOIN revisions r ON r.note=n.id AND r.revision=n.revision-1
        LEFT JOIN project_records p ON p.note=r.note AND p.revision=r.revision
        WHERE n.project=? AND n.owner=? AND n.scope='private' AND n.status='active'
          AND json_valid(r.record) AND json_extract(r.record,'$.id')=n.id
          AND json_extract(r.record,'$.revision')=r.revision
          AND json_extract(r.record,'$.project')=n.project AND json_extract(r.record,'$.owner')=n.owner
          AND json_extract(r.record,'$.scope')='private' AND json_extract(r.record,'$.status')='active'
    """, (json.dumps(ids), *who))
    prior = {}
    with local_scan():
        for uid, raw, payload in rows:
            old = json.loads(raw)
            if not all(isinstance(old.get(k), str) for k in ("title", "body", "client")):
                continue
            record = json.loads(payload) if payload else {}
            if payload:
                if (not isinstance(record, dict) or not isinstance(record.get("evidence"), str)
                        or (record.get("topic"), record.get("branch")) != (topic, branch)):
                    continue
                stated = evidence.branch_of(dict(title=old["title"], body=old["body"] + "\n" + record["evidence"]))
                if stated not in ("", branch):
                    continue
            elif evidence.branch_of(old) != branch or project_discovery.extract(old)[0] != topic:
                continue
            prior[uid] = old, record
    return prior


def _updates(db, who, topic, branch, panel, local):
    # The baseline is the preceding revision, not a guessed last-read time.
    points = {p["id"]: p for field in ("goal", "environment", "blockers", "todos", "changes",
                                       "decisions", "progress") for p in panel[field]}
    previous = _previous(db, who, topic, branch, [uid for uid, p in points.items() if p["revision"] > 1])
    for uid in sorted(points, key=lambda i: (local[i]["updated"], i), reverse=True):
        row, point = local[uid], points[uid]
        if row["revision"] > 1 and uid not in previous:
            continue
        old, record = previous.get(uid, ({}, {}))
        title = re.split(r"[。！？!?；;\r\n]", row["title"], 1)[0].strip()[:44] or "项目记录"
        kind = text = None
        stage = point["stage"]
        if record and stage in _PHASES and record.get("stage") != stage:
            kind, text = "changed", f"「{title}」的阶段记录已更新为“{_PHASES[stage]}”。"
        elif not (project_activity._HISTORY.search(row["title"]) or stage == "proposed"
                  or project_activity._CONDITION.search(row["body"])):
            for match in project_activity._PARTS.finditer(row["body"]):
                part = match.group().strip().rstrip("。；;！!")
                if (not part or len(part) > 80 or part in old.get("body", "")
                        or project_activity._HISTORY.search(part) or project_activity.mixed(part)
                        or evidence._NEGATIVE.search(part) or evidence._UNCERTAIN.search(part)):
                    continue
                if re.search(r"已(?:经)?(?:办结|完成|解决|解除|关闭|修复)", part):
                    kind, text = "closed", f"「{title}」记录了办结进展，{part}。"
                    break
                if re.search(r"已(?:改为|改用|迁至|调整为|切换到)|(?:测试|回归)已?通过", part):
                    kind, text = "changed", f"「{title}」有新进展，{part}。"
                    break
        if not kind and old and (old["body"] != row["body"] or old["title"] != row["title"]):
            field = "正文" if old["body"] != row["body"] else "标题"
            kind, text = "revised", f"「{title}」的{field}已修订至第 {row['revision']} 版。"
        if kind:
            panel["updates"].append(dict(id=uid, revision=row["revision"], kind=kind, text=text))
            if len(panel["updates"]) == 8:
                break


def _panel(db, who, topic, branch, entries, links, entities, impact, supports):
    panel = empty()
    hidden = _conflicts(entries, links, panel["conflicts"])
    formal = [(r, rec) for r, rec, _ in entries if r["id"] not in hidden]
    claims, blocked = evidence.milestones(db, who, formal, branch)
    valid = {c["id"]: c for c in claims if c["stage"] not in blocked
             or evidence._later_release(c, blocked[c["stage"]])}
    records = []
    for row, rec in formal:
        meta = valid.get(row["id"])
        if not meta and rec["stage"] in evidence.STAGES:
            continue
        records.append((row, meta or evidence.item(db, who, row, "unknown", branch, formal=rec)))
    for row, link in links:
        if link.get("conflict") or row["id"] in hidden or _hidden_support(link, hidden):
            continue
        stage = link["direct"] if not entries and link["direct"] else "unknown"
        meta = evidence.item(db, who, row, stage, branch)
        meta["pending"] = link["state"] not in ("auto", "accept")
        if link["state"] == "accept" and link["support"]:
            meta["support"] = link["support"]
            if link.get("anchors"):
                meta["anchors"] = link["anchors"]
        records.append((row, meta))
    records.sort(key=lambda pair: (pair[0]["updated"], pair[0]["id"]), reverse=True)
    local = {r["id"]: r for r, _ in records}
    if impact is None:
        panel["sites"] = project_sites.project(who, topic, branch, records, local, entities, formal)
    included = {}
    facts, by_id, mixed = {}, {}, set()
    for row, meta in records:
        targets = []
        for uid in json.loads(row["related"]):
            target = local.get(uid) or entities.get(uid)
            if target is not None and uid != row["id"]:
                targets.append(target)
        for target in [row, *targets]:
            if target["kind"] == "entity":
                included[target["id"]] = target
        _relations(panel, row, targets, meta, impact)
        if impact is not None:
            continue
        stage = meta["stage"]
        text = row["body"]
        # A fragment such as "回归通过" does not identify its subject. Only
        # self-contained property statements may merge across source titles.
        subject = row["title"]
        if row["kind"] == "fact" and review.PROPERTY.fullmatch(text.rstrip("。.")):
            subject = ""
        key = _key(who, topic, branch, stage, row["kind"], subject, text, sorted(json.loads(row["related"])))
        source = {k: meta[k] for k in ("id", "revision", "event", "occurred", "source", "client", "certainty", "branch")}
        source["evidence"] = meta["evidence"][:240]
        source["role"] = _STAGES.get(stage, "changes")
        if supports is not None and impact is None:
            # Already filtered at read time by the learning subsystem. Never
            # widen the grant or count a repeated receipt as a new fact.
            source["supports"] = [
                {k: receipt[k] for k in ("event", "channel", "occurred")}
                for receipt in supports(db, who, row["id"], row["revision"])
            ]
        if meta.get("support"):
            source["support"] = meta["support"]
            if meta.get("anchors"):
                source["anchors"] = meta["anchors"]
        if key in facts:
            by_id[row["id"]] = facts[key]
            facts[key]["sources"].append(source)
            continue
        point = dict(id=row["id"], revision=row["revision"], fact_id=key, text=text[:240],
                     title=row["title"], truncated=len(text) > 240,
                     stage=stage, branch=branch, occurred=meta["occurred"], certainty=meta["certainty"],
                     sources=[source])
        by_id[row["id"]] = facts[key] = point
        if stage not in ("unknown", "proposed") and project_activity.mixed(text):
            mixed.add(key)
        if len(panel["changes"]) < 24:
            panel["changes"].append(point)
    if impact is not None:
        return panel
    for i, point in enumerate(panel["changes"]):
        if point["fact_id"] in mixed:
            panel["changes"][i] = dict(point, stage="unknown", certainty="reported",
                                       sources=[dict(src, role="changes", certainty="reported")
                                                for src in point["sources"]])
    seen = set()
    for uid, field, text in project_activity.excerpts(records, topic):
        point = by_id[uid]
        key = field, point["fact_id"], text
        if key in seen or len(panel[field]) >= 24:
            continue
        seen.add(key)
        # The record's confirmation covers its milestone, never a neighboring plan.
        other = point["fact_id"] in mixed and field != _STAGES.get(point["stage"])
        excerpt = dict(point, text=text, truncated=False, sources=[])
        if other:
            excerpt.update(stage="unknown", certainty="reported")
        for src in point["sources"]:
            ref = dict(src, role=field)
            if other:
                ref["certainty"] = "reported"
            if other or src["evidence"] == point["text"]:
                ref["evidence"] = text
            excerpt["sources"].append(ref)
        panel[field].append(excerpt)
    _updates(db, who, topic, branch, panel, local)
    panel["entities"] = [dict(id=r["id"], revision=r["revision"], name=r["title"],
                              kind="entity", text=r["body"][:240], branch=branch)
                         for r in included.values()]
    return panel


def snapshot(db, actor, encoder, *, topic=None, branch="", impact=None):
    """One shared permission gate and one pass per input set, independent of group count."""
    import project_discovery as discovery

    if not evidence.authorized(db, actor):
        return [], {}
    who = actor["project"], actor["user"]
    scope = evidence.visible_scope(db, actor)
    pool = list(evidence.formal_pool(db, scope))
    rows = {}
    groups = discovery.groups(db, actor, encoder, _scope=scope, _formal=pool, _rows=rows)
    formal, links = defaultdict(list), defaultdict(list)
    refs = set()
    for row, rec, disputed in pool:
        if rec["branch"] == branch and (topic is None or topic == rec["topic"]):
            formal[rec["topic"]].append((row, rec, disputed))
            if not disputed:
                refs.update(json.loads(row["related"]))
    for group in groups:
        name = group["topic"]
        if topic is not None and topic != name:
            continue
        for link in group["links"]:
            if (link["branch"] == branch and link["state"] != "reject"
                    and (link["state"] in ("auto", "accept") or link["direct"] or link.get("conflict"))):
                row = rows[link["id"]]
                links[name].append((row, link))
                refs.update(json.loads(row["related"]))
    entities = _entities(db, scope, refs, branch)
    supports = None
    if impact is None and evidence.has_table(db, "managed_support"):
        import managed_learning
        supports = getattr(managed_learning, "supports", None)
    panels = {name: _panel(db, who, name, branch, formal[name], links[name], entities, impact, supports)
              for name in sorted(formal.keys() | links.keys())}
    return groups, panels


def indirect(panels, target, branch):
    """Two directed joins over this authorized snapshot only, never recursion.

    Index by both endpoint IDs and current revisions. Multiple current targets
    for a node make its deployment ambiguous. Repeated receipts for one edge
    need only one witness and must not multiply the number of paths.
    """
    outgoing = defaultdict(dict)
    for topic, panel in panels.items():
        for edge in panel.get("_deployments", ()):
            if edge["kind"] != "deployed_on" or edge["branch"] != branch or edge.get("status") != "explicit":
                continue
            start = edge["source"], edge["source_revision"]
            end = edge["target"], edge["target_revision"]
            prior = outgoing[start].get(end)
            if not prior or (edge["occurred"] or 0) > (prior["occurred"] or 0):
                outgoing[start][end] = dict(topic=topic, **edge)

    for start, destinations in outgoing.items():
        if len(destinations) != 1:
            continue
        middle, first = next(iter(destinations.items()))
        following = outgoing.get(middle)
        if not following or len(following) != 1:
            continue
        end, second = next(iter(following.items()))
        if end[0] != target or len({start[0], middle[0], end[0]}) != 3:
            continue
        if start in outgoing.get(end, {}) or middle in outgoing.get(end, {}):
            continue
        yield dict(kind="indirect", status="inferred", topic=first["topic"], branch=branch,
                   source=start[0], source_revision=start[1], target=end[0], target_revision=end[1],
                   path=[first, second])
