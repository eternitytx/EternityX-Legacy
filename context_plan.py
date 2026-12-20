"""Plan a bounded local project continuation on the same snapshot as retrieval."""

import json
import re

import agent_tools
import context_preview
import evolution
import project_discovery
import project_evidence
from ranking import normalize, terms


_RESUME = re.compile(r"继续|接手|接着|交接|进度|进展|下一步|阻塞|待办|恢复开发|\b(?:resume|continue|progress)\b", re.I)
_RELEASE = re.compile(r"上线|发布|投产|部署(?=完成|了|吗|呢|到哪|在哪|[?？]|$)|\b(?:released?|deployed|is it live)\b", re.I)
# A procedure or artifact can mention a release without asking for its status.
_PROCEDURE = re.compile(
    r"(?:上线|发布|投产)(?:之?[前后]|时(?!间|刻)|流程|规范|文案|公告|渠道|清单|步骤|指南|操作|说明|会(?!不会)|材料|模板|规则|注意事项)"
    r"|(?:如何|怎样|怎么)(?:操作|进行)?(?:上线|发布|投产)(?!了|过)"
)
_STAGE_CHECK = re.compile(
    r"(?:上线|发布|投产)(?:之后|后).{0,12}(?:验收|通过|交付|回滚|撤回)"
    r"|(?:上线|发布|投产)(?:时间|日期|时刻)"
)


def _release_request(query):
    return bool(_STAGE_CHECK.search(query) or _RELEASE.search(_PROCEDURE.sub(" ", query)))


_FOLLOWUP = re.compile(
    r"(?:请问|那|那么)?(?:继续|接着|接手)?(?:这个项目|该项目|这个|它|上次的项目)?"
    r"(?:现在|目前)?(?:是否|有无|有没有|还没)?(?:已经|已)?"
    r"(?:上线|发布|投产|部署|测试|回归|验收|进度|进展|下一步|待办|阻塞|到哪一步|怎么样)"
    r"(?:通过|完成|到哪一步|如何|怎么样)?(?:了|了吗|了没|吗|呢|没有|了没有)?[?？。]?"
    r"|(?:继续|接着|接手)(?:上次的项目|这个项目|该项目|它)[?？。]?"
    r"|(?:它|这个项目|该项目)?(?:上线|发布|投产)(?:之?后(?:有|有没有|是否已)?验收(?:通过)?(?:了)?吗"
    r"|(?:时间|日期)(?:是什么|是何时|是哪天)?)[?？。]?"
    r"|(?:was it released|is it live|continue this project)\??", re.I,
)
_NAMED_STATUS = re.compile(
    r"(?:请问|请查一下|帮我查一下|请确认|请问一下|那|那么)?(?:这个项目的)?"
    r"([\w.+-]{2,80}?)(?:项目)?(?:现在|目前)?(?:已经|是否|已)?"
    r"(?:上线|发布|部署|投产)(?:了|了吗|了没|吗|呢|没有|了没有|(?:到|在)哪(?:台|里|儿)?(?:了|呢)?|"
    r"(?:时间|日期)(?:是什么|是何时|是哪天)?|之?后(?:有|有没有|是否已)?验收(?:通过)?(?:了)?吗)?[?？。]?"
)
_RELATION = re.compile(r"关联|依赖|相关服务|运行哪些服务|部署哪些服务|\bdependencies\b", re.I)
_TRAILING_PREF = re.compile(r"(?:的?(?:默认语言|语言|输出格式|排版|格式|规范|规则|偏好|要求|习惯|约定))+$")
_NAMED = re.compile(r"(?:请)?(?:继续|接手|接着|resume |continue )\s*([\w.+ -]{2,80}?)(?:项目)?[。?？]?", re.I)


def release_followup(query):
    return bool(_FOLLOWUP.fullmatch(query) and _RELEASE.search(query))


def release_label(state, projection):
    if state == "unknown":
        return projection["release_note"] if projection["release"] == "unknown" else "尚无上线证据"
    return "本人确认已上线" if state == "confirmed" else "有上线记录，待本人确认"


_INTENT_ONLY = re.compile(
    r"计划|预计|将于|暂定|拟于|尚待|(?:拟|待|准备|即将|打算|将要)(?=(?:正式|生产)?(?:上线|发布|部署|投产))"
    r"|\b(?:proposed|planned|pending|scheduled|upcoming|tentative)\b", re.I,
)


def _release_warning(db, actor, topic, branch):
    """Planning and test-only barriers do not assert a negative release outcome."""
    for row, record in project_evidence.formal_rows(db, actor, topic, branch):
        text = "\n".join((row["title"], row["body"], record["evidence"]))
        if record["stage"] != "released" and not project_evidence.denied("released", text):
            continue
        # Keep conditions even in a plan or a separate clause. Never turn a
        # blocked milestone back into evidence by rewriting its source.
        residual = _INTENT_ONLY.sub(" ", text)
        if (project_evidence._NEGATIVE.search(residual) or project_evidence._UNCERTAIN.search(residual)
                or project_evidence._PENDING.search(residual)
                or re.search(r"只有|前提|才能|才可|若|满足条件|视情况", residual)):
            return True
    return False


def reviewed_projection(db, actor, encoder, topic, branch):
    """Only current formal references may carry a release label into either reader."""
    data = project_discovery.evidence(db, actor, encoder, topic, branch=branch)
    if (data["release"] == "unknown" and data["release_note"] == "上线记录含否定或条件，需核对"
            and not _release_warning(db, actor, topic, branch)):
        data = dict(data, release_note="尚无上线证据")
    releases = data["stages"]["released"]
    if not releases and not any(r["stage"] == "released" for r in data["items"]):
        return data
    # A deployment plan can be mislabeled as a release. Inspect the full
    # underlying revision, including text outside the eventual excerpt.
    projected = {(r["id"], r["revision"], r["certainty"]) for r in data["items"]
                 if r["branch"] == branch and r["stage"] == "released"}
    allowed = set()
    for row, record in project_evidence.formal_rows(db, actor, topic, branch):
        key = (row["id"], row["revision"], record["certainty"])
        if record["stage"] != "released" or key not in projected or data["release"] == "unknown":
            continue
        text = "\n".join((row["title"], row["body"], record["evidence"]))
        if (re.search(r"测试|回归|试运行|预演|联调|试点", text)
                and not re.search(r"(?:已|完成|成功)(?:经)?(?:正式)?(?:上线|发布|投产)|"
                                  r"(?:上线|发布|投产)(?:成功|完成)|生产回执", row["body"] + "\n" + record["evidence"])):
            continue
        if (project_evidence._UNCERTAIN.search(text) or project_evidence._NEGATIVE.search(text)
                or re.search(r"准备部署|待部署|拟部署|将部署|安排部署|部署安排|预定|待执行|尚待|"
                             r"排期|明天|明日|下周|即将|测试环境|预发布环境|演练|"
                             r"(?i:\b(?:plan|planning|scheduled|will|staging)\b)", text)):
            continue
        allowed.add(key)
    valid = [r for r in releases if r["branch"] == branch and r["stage"] == "released"
             and (r["id"], r["revision"], r["certainty"]) in allowed]
    state = valid[0]["certainty"] if valid else "unknown"
    note = release_label(state, data)
    return dict(data, release=state, release_note=note,
                stages=dict(data["stages"], released=valid),
                items=[r for r in data["items"] if r["stage"] != "released"] + valid)


def _only(allowed, pairs):
    where, args = allowed
    if not pairs:
        return where + " AND 0", args
    return (where + """ AND (n.id,n.revision) IN (
             SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') FROM json_each(?))""",
            (*args, json.dumps(pairs)))


def _branches(db, allowed, topic):
    where, args = allowed
    return {r[0] for r in db.execute("""
        SELECT DISTINCT json_extract(p.payload,'$.branch')
        FROM project_records p CROSS JOIN notes n ON n.id=p.note AND n.revision=p.revision
        WHERE json_extract(p.payload,'$.topic')=? AND """ + where, (topic, *args))}


def manual_branch(db, allowed, branch):
    """Use the server's exact collected title suffix. Incidental mentions do not grant scope."""
    where, args = allowed
    suffix = " · 分支 " + branch
    sql = """SELECT n.id,n.revision,n.title,n.body,
             (SELECT p.payload FROM project_records p WHERE p.note=n.id AND p.revision=n.revision) payload
             FROM notes n WHERE """ + where + """ AND (
             substr(n.title, -length(?))=? OR EXISTS (SELECT 1 FROM project_records p
              WHERE p.note=n.id AND p.revision=n.revision AND json_extract(p.payload,'$.branch')=?))"""
    pairs = []
    for row in db.execute(sql, (*args, suffix, suffix, branch)):
        rec = json.loads(row["payload"] or "{}")
        if rec and rec["branch"] != branch:
            continue
        stated = project_evidence.branch_of(dict(title=row["title"], body=row["body"] + "\n" + rec.get("evidence", "")))
        if stated == branch or (rec and stated == ""):
            pairs.append((row["id"], row["revision"]))
    return _only(allowed, pairs)


def compatible(gate, row, record):
    """Generic search cannot use a rank tie to select among parallel branches."""
    if not record:
        return project_evidence.branch_of(row) in ("", gate.branch)
    if gate.literal_topic and record["topic"] != gate.literal_topic:
        return False
    stated = project_evidence.branch_of(dict(title=row["title"], body=row["body"] + "\n" + record["evidence"]))
    if stated is None or (stated and stated != record["branch"]):
        return False
    if gate.branch:
        return record["branch"] == gate.branch
    if not record["branch"]:
        return True
    return _branches(gate.db, gate.allowed, record["topic"]) == {record["branch"]}


def _prior(db, actor, encoder):
    row = context_preview.last_project(db, actor)
    if not row:
        return None
    record = agent_tools.record_for(db, row)
    if record:
        return record["topic"], record["branch"], (row["id"], row["revision"])
    link = db.execute("""
        SELECT topic,decision FROM discovery_index WHERE project=? AND owner=? AND note=? AND revision=?
    """, (actor["project"], actor["user"], row["id"], row["revision"])).fetchone()
    if link:
        if link["decision"] == "reject" or not project_discovery.enabled(db, (actor["project"], actor["user"])):
            return None
        # Alias-only links depend on both the source and the still-live anchor.
        matches = [group["topic"] for group in project_discovery.groups(db, actor, encoder)
                   if any(l["id"] == row["id"] and l["revision"] == row["revision"]
                          and (l["state"] in ("accept", "auto") or l["direct"]) for l in group["links"])]
        topic = matches[0] if len(matches) == 1 else None
    else:
        topic, _, _ = project_discovery.extract(row)
    if topic:
        return topic, project_evidence.branch_of(row), (row["id"], row["revision"])
    return None


def _direct(db, allowed, topic):
    """Read an explicitly named fact even before indexing, without attaching it to a project."""
    where, args = allowed
    sql = """SELECT n.* FROM notes n WHERE n.kind IN ('decision','event','fact') AND n.scope='private'
             AND NOT EXISTS(SELECT 1 FROM project_records p WHERE p.note=n.id AND p.revision=n.revision)
             AND NOT EXISTS(SELECT 1 FROM discovery_index d WHERE d.note=n.id
                           AND d.decision='reject')
             AND (instr(lower(n.title),?)>0 OR instr(lower(n.body),?)>0) AND """ + where
    for row in db.execute(sql, (normalize(topic), normalize(topic), *args)):
        name, strength, _ = project_discovery.extract(row)
        if normalize(name) != normalize(topic):
            continue
        stage = project_evidence.direct(dict(row, strength=strength, decision=""))
        branch = project_evidence.branch_of(row)
        if stage and branch is not None:
            yield dict(id=row["id"], revision=row["revision"], branch=branch, direct=stage)


def _unconfirmed_alias(db, allowed, actor, name):
    """An unresolved declaration must not re-enter through a literal or vector hit."""
    if not project_discovery.enabled(db, (actor["project"], actor["user"])):
        return False
    import project_links

    where, args = allowed
    sql = """SELECT n.title,n.body,n.client,d.decision FROM discovery_index d JOIN (
             SELECT * FROM notes n WHERE """ + where + """) n
             ON n.id=d.note AND n.revision=d.revision AND n.owner=d.owner AND n.project=d.project
             WHERE n.scope='private' AND (d.strength=3 OR d.decision LIKE 'accept:%')
             AND (instr(lower(n.title),?)>0 OR instr(lower(n.body),?)>0)"""
    key = normalize(name)
    return any(row["decision"].startswith("accept:") or key in set(project_links._alias_keys(row))
               for row in db.execute(sql, (*args, key, key)))


def _preferences(db, allowed, query, topic):
    """A task like writing a report may have an independent, scoped preference."""
    words = terms(normalize(query).replace(normalize(topic), ""))
    if not words:
        return
    where, args = allowed
    sql = """SELECT n.id,n.revision,n.title,n.body FROM notes n WHERE n.kind='preference'
             AND n.scope='private' AND NOT EXISTS(SELECT 1 FROM project_records b
               WHERE b.note=n.id AND b.revision=n.revision) AND """ + where
    for row in db.execute(sql + " ORDER BY n.updated DESC,n.id DESC", args):
        subject = _TRAILING_PREF.sub("", normalize(row["title"])).strip()
        if (len(subject) >= 2 and terms(subject) and terms(subject) <= words and subject in normalize(query)
                and project_evidence.branch_of(row) == ""):
            yield row["id"], row["revision"]


def _related(db, actor, allowed, seeds, topic, branch):
    """Only explicit edges whose two revisions and private audience still match."""
    ids = evolution.neighbors(db, actor, set(seeds))[:32]
    if not ids:
        return
    where, args = allowed
    for row in db.execute("""SELECT n.* FROM notes n WHERE n.scope='private'
            AND n.id IN (SELECT value FROM json_each(?)) AND """ + where, (json.dumps(ids), *args)):
        record = agent_tools.record_for(db, row)
        if record and (record["topic"], record["branch"]) != (topic, branch):
            continue
        if not record and project_evidence.branch_of(row) not in ("", branch):
            continue
        yield row["id"], row["revision"]


# The projection is a selector, never a new authority for text or release.
# Callers must also intersect these references with their own visible rows.
ROLES = {"progress": "上一阶段", "blockers": "阻塞", "todos": "下一步"}


def handover_roles(db, actor, encoder, topic, branch, *, blocked=None):
    discover = getattr(project_discovery, "handover", None)
    if not discover or not project_evidence.authorized(db, actor):
        return {}
    data = discover(db, actor, encoder, topic, branch=branch)
    excluded = {edge[side] for edge in data.get("conflicts", ()) for side in ("left", "right")}
    excluded.update(row[0] for row in db.execute("""
        SELECT note FROM discovery_index WHERE project=? AND owner=? AND decision='reject'
    """, (actor["project"], actor["user"])))
    if blocked is not None:
        blocked.update(excluded)
    roles = {key: {} for key in ROLES}
    for key, candidates in roles.items():
        for point in data.get(key, ()):
            ref = point["id"], point["revision"]
            text = point["text"]
            if (point["branch"] != branch or ref[0] in excluded or not text.strip()
                    or len(text) > 240 or point["stage"] == "proposed"):
                continue
            candidates.setdefault(ref, text)
    return roles


def requested_role(query):
    requested = [key for key, pattern in (("blockers", "阻塞"), ("todos", "下一步|待办"),
                                           ("progress", "进度|进展")) if re.search(pattern, query)]
    return requested[0] if len(requested) == 1 else None


def _continuation(gate, actor, encoder, topic, branch, live, wanted):
    from automatic import receipt_window

    roles = handover_roles(gate.db, actor, encoder, topic, branch)
    visible = set(live)
    selected = {}
    for key, candidates in roles.items():
        if wanted and key != wanted:
            continue
        for ref, quote in candidates.items():
            if ref not in visible:
                continue
            source = gate.db.execute("""SELECT n.body FROM notes n
                LEFT JOIN project_records p ON p.note=n.id AND p.revision=n.revision
                WHERE n.id=? AND n.revision=? AND n.scope='private' AND n.status='active'
                  AND n.project=? AND n.owner=? AND (p.note IS NULL OR
                  (json_extract(p.payload,'$.topic')=? AND json_extract(p.payload,'$.branch')=?))""",
                (*ref, actor["project"], actor["user"], topic, branch)).fetchone()
            if not source or not (bounds := receipt_window(source[0], quote)):
                continue
            if gate.receipts.setdefault(ref, bounds) == bounds:
                selected[key] = ref
                break
    return selected


def _project(gate, allowed, actor, encoder, topic, branch, prior):
    db = gate.db
    formal = _branches(db, allowed, topic)
    if branch in formal and next(project_evidence.formal_rows(db, actor, topic, branch), None) is None:
        formal.discard(branch)
    branches = set(formal)
    links = []
    if not branch or branch not in formal:
        for group in project_discovery.groups(db, actor, encoder, topic=topic):
            links.extend(link for link in group["links"] if link["state"] in ("auto", "accept") or link["direct"])
        indexed = {(link["id"], link["revision"]) for link in links}
        links.extend(link for link in _direct(db, allowed, topic)
                     if (link["id"], link["revision"]) not in indexed)
        branches.update(link["branch"] for link in links if link["branch"] is not None)
    if not branch and "" not in branches and branches:
        if len(branches) != 1:
            gate.trace["ambiguous"] = 1
            return _only(allowed, [])
        branch = next(iter(branches))
    gate.topic, gate.branch = topic, branch
    gate.trace["branch_scoped"] = int(bool(branch))
    projection = reviewed_projection(db, actor, encoder, topic, branch)
    claims = {(r["id"], r["revision"]): r["stage"] for r in projection["items"]
              if r["branch"] == branch and r["stage"] != "proposed"}
    if branch:
        gate.branch_anchors.update(uid for uid, _ in claims)
    # A project association can supply background but has no verified stage.
    if branch not in formal:
        for link in links:
            if link["branch"] == branch:
                claims.setdefault((link["id"], link["revision"]), link["direct"] or "unknown")
                if branch and link["branch"] == branch:
                    gate.branch_anchors.add(link["id"])
                if link.get("binding") and link.get("state") == "accept":
                    gate.project_bindings[link["id"]] = link["binding"]
    else:
        for row, record in project_evidence.formal_rows(db, actor, topic, branch):
            if record["stage"] == "unknown":
                claims[(row["id"], row["revision"])] = "unknown"
                if branch:
                    gate.branch_anchors.add(row["id"])
    # A local milestone displaces inferred local progress. A project-wide
    # decision still applies unless this branch has its own decision.
    release = _release_request(gate.query)
    if branch and not release and "decided" not in claims.values():
        general = project_discovery.evidence(db, actor, encoder, topic, branch="")
        for item in general["stages"]["decided"]:
            if item["branch"] == "":
                claims[(item["id"], item["revision"])] = "decided"
        if "" not in formal:
            for link in _direct(db, allowed, topic):
                if link["branch"] == "" and link["direct"] == "decided":
                    claims[(link["id"], link["revision"])] = "decided"
    if not claims or (prior and prior not in claims):
        return _only(allowed, [])
    # A date range, lifetime exclusion or other active filter may already have
    # removed a reference. Never let that reference select a preference or edge.
    where, args = _only(allowed, list(claims))
    live = list(map(tuple, db.execute("SELECT n.id,n.revision FROM notes n WHERE " + where
                                     + " ORDER BY n.updated DESC,n.id DESC", args)))
    if not live or (prior and prior not in live):
        return _only(allowed, [])
    order = ("released", "tested", "implemented", "decided", "accepted", "unknown") if release else (
        "decided", "tested", "implemented", "released", "accepted", "unknown")
    first = {}
    for ref in live:
        first.setdefault(claims[ref], ref)
    preferred = [first[stage] for stage in order if stage in first]
    if not preferred:
        return _only(allowed, [])
    if release and "验收" in gate.query and "accepted" in first:
        preferred.remove(first["accepted"])
        preferred.insert(int("released" in first), first["accepted"])
    if release:
        # If a release is filtered out at admission, the remaining test or
        # decision still needs an explicit unknown status. Bind each positive
        # label to its own revision, not the newest claim in the projection.
        notes = {(r["id"], r["revision"]): release_label(r["certainty"], projection)
                 for r in projection["stages"]["released"]}
        fallback = release_label("unknown", projection)
        for ref in live:
            gate.annotation[ref] = notes.get(ref, fallback)
    roles = {}
    if not release and _RESUME.search(gate.query):
        wanted = requested_role(gate.query)
        roles = _continuation(gate, actor, encoder, topic, branch, live, wanted)
        if wanted and getattr(project_discovery, "handover", None):
            # Only the live role may answer a direct follow-up. Changes and
            # other milestones are history, not a fallback queue of tasks.
            if wanted not in roles:
                return _only(allowed, [])
            preferred = [roles[wanted]]
            live = []
        elif claims[preferred[0]] == "unknown" and roles:
            preferred.insert(0, next(iter(roles.values())))
    uid, rev = preferred[0]
    gate.priority[uid] = rev, "project"
    if not release:
        for uid, rev in _preferences(db, allowed, gate.query, topic):
            if uid not in gate.priority:
                gate.priority[uid] = rev, "preference"
                break
        if _RELATION.search(gate.query):
            for uid, rev in _related(db, actor, allowed, [preferred[0][0]], topic, branch):
                gate.priority.setdefault(uid, (rev, "relation"))
    for uid, rev in [*roles.values(), *preferred[1:], *live]:
        gate.priority.setdefault(uid, (rev, "project"))
    return _only(allowed, [(uid, rev) for uid, (rev, _) in gate.priority.items()])


def plan(gate, allowed, actor, encoder, branch):
    query = gate.query
    gate.trace.update(ambiguous=0, branch_scoped=int(bool(branch)), project_matches=0,
                      preference_matches=0, relation_matches=0, followup=0)
    hint = project_evidence.branch_of(dict(title="", body=query))
    if hint is None or (hint and branch and branch != hint):
        gate.trace["ambiguous"] = 1
        return _only(allowed, [])
    gate.branch = branch = branch or hint
    prior = None
    release = _release_request(query)
    resume = bool(_RESUME.search(query))
    alias_ref = None
    procedure = not release and bool(_PROCEDURE.search(query))
    if _FOLLOWUP.fullmatch(query):
        gate.trace["followup"] = 1
        anchor = _prior(gate.db, actor, encoder)
        if not anchor or (branch and branch != anchor[1]):
            gate.trace["ambiguous"] = 1
            return _only(allowed, [])
        topic, previous_branch, prior = anchor
        branch = branch or previous_branch
    elif resume or release or branch or procedure:
        topic = None
        if gate.has_records or project_discovery.enabled(gate.db, (actor["project"], actor["user"])):
            topic = project_discovery.resolve(gate.db, actor, encoder, query)
        # A checkout scopes ordinary questions but cannot turn an incidental
        # project name into a request for a milestone bundle. Keep ambiguity
        # rejection, candidate ACLs, branch tags and normal relevance checks.
        if topic and not (resume or release):
            gate.literal_topic = topic
            gate.named_resume = True
            topic = None
        simple = _NAMED.fullmatch(query)
        named_query = simple or (_NAMED_STATUS.fullmatch(query) if release else None)
        if named_query and actor["private"] and not hint:
            import project_alias

            label = named_query[1].strip()
            alias = project_alias.resolve(gate.db, actor, label)
            if alias:
                canonical, alias_ref = alias
                if (not canonical or topic is not None and normalize(topic) != normalize(canonical)
                        or next(_direct(gate.db, allowed, label), None)):
                    gate.trace["ambiguous"] = 1
                    return _only(allowed, [])
                topic = canonical
                gate.alias_ref = alias_ref
                gate.trace["confirmed_alias"] = 1
                gate.named_resume = True
        if topic is None and simple:
            gate.named_resume = True
            name = simple[1].strip()
            if name and actor["private"] and next(_direct(gate.db, allowed, name), None):
                topic = name
            elif name and actor["private"] and _unconfirmed_alias(gate.db, allowed, actor, name):
                topic = ""
    else:
        topic = None
    # A status question with no verified subject must not fall through to
    # generic vector search, even when all available vectors are identical.
    if not prior and release:
        named = _NAMED_STATUS.fullmatch(query) if not hint else None
        if named:
            name = named[1]
            # Substring resolution alone must not certify a similarly named project.
            if topic and not alias_ref and normalize(topic) != normalize(name):
                topic = ""
            elif topic is None:
                topic = name if actor["private"] and next(_direct(gate.db, allowed, name), None) else ""
        elif topic is None and (_STAGE_CHECK.search(query) or re.search(
                r"项目|了吗|了没|是否|有没有|[?？]|\b(?:was|is|has)\b", query, re.I)):
            topic = ""
    if topic == "":
        gate.trace["ambiguous"] = 1
        return _only(allowed, [])
    if topic or resume or gate.literal_topic:
        where, args = allowed
        allowed = (where + """ AND NOT EXISTS (SELECT 1 FROM discovery_index d
                   WHERE d.note=n.id AND d.owner=n.owner AND d.project=n.project AND d.decision='reject')""", args)
    if topic:
        return _project(gate, allowed, actor, encoder, topic, branch, prior)
    if branch and gate.has_records:
        where, args = allowed
        return (where + """ AND NOT EXISTS (SELECT 1 FROM project_records b
                 WHERE b.note=n.id AND b.revision=n.revision AND json_extract(b.payload,'$.branch')<>?)""",
                (*args, branch))
    return allowed
