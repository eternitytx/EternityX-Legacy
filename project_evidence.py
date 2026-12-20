"""Read-only evidence projections. No inferred project link certifies a milestone."""
from datetime import datetime
import json
import re
import time
import unicodedata

import automatic
import evolution
from file_guard import local_scan

STAGES = ("proposed", "decided", "implemented", "tested", "released", "accepted")
_UNCERTAIN = re.compile(
    r"如果|除非|假设|假如|取决于|可能|建议|计划|预计|将于|考虑|暂定|拟于|待核|待确认|"
    r"推测|猜测|假定|是否|[?？]|通过后|实现后|完成后|等到|作为前提|条件是|一旦|据说|听说|据称|助手|转述|网页|模型生成|示例|不属于|无关|"
    r"(?i:\b(?:if|unless|maybe|proposed|planned|unverified|suggested|might)\b)"
)
_NEGATIVE = re.compile(
    r"尚未|从未|并未|没有|不曾|未|并非|不是|不能|不可|不再|不在|不会|否认|撤回|作废|撤销|取消|回滚|"
    r"失败|待定|未定|不通过|不属实|未经|尚无|无.{0,8}证据|未知|(?i:\b(?:no|not|never|failed|reverted)\b)"
)
_PENDING = re.compile(
    r"下线|撤版|不确定|尚待|(?:拟|待|准备|即将|打算|将要)(?:正式|生产)?(?:上线|发布|部署|验收|投产)"
    r"|(?i:\b(?:pending|scheduled|upcoming|tentative)\b)"
)
_PRODUCTION = re.compile(r"生产(?:环境|回执|发布|部署|已)|正式(?:环境|发布|上线)|已上线|已投产")
_TERMS = {
    "decided": r"决定|确认|试运行|试点|试跑|试用|联调|预演",
    "implemented": r"实现|开发|编码",
    "tested": r"测试|回归",
    "released": r"上线|发布|投产|部署|下线|撤版|回滚|(?i:\b(?:released?|deploy(?:ed|ment)?)\b)",
    "accepted": r"验收|(?i:\baccept(?:ed|ance)\b)",
}
_PILOT = re.compile(
    r"(?:试运行|试点|试用|试跑|预演|联调)(?:位置|地点)?(?:为|是|[:：]|改在|改到|改为|调整到|换到)"
    r"|(?:先)?在[\w.-]{1,40}(?:试运行|试点|试用|试跑|预演|联调)"
)
_DECIDED = re.compile(r"我(?:们)?(?:已经|已)?(?:决定|确认|敲定)|本人确认|已决定|决定采用|最终决定|确认采用")
_OUTCOME = {
    "implemented": re.compile(r"已(?:经)?实现|开发已完成|已完成开发"),
    "tested": re.compile(r"(?:测试|回归)(?:已)?通过|已通过(?:测试|回归)"),
}


def authorized(db, actor):
    if not evolution._private(actor):
        return False
    who = actor["project"], actor["user"]
    if not db.execute("SELECT 1 FROM members WHERE project=? AND user=?", who).fetchone():
        return False
    return not actor.get("id") or bool(db.execute(
        """SELECT 1 FROM clients WHERE project=? AND user=? AND id=? AND private=1
           AND access=? AND (expires=0 OR expires>?)""",
        (*who, actor["id"], actor["access"], time.time())).fetchone())


def has_table(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def branch_of(row):
    """Keep case. Ambiguous and unparsed branch mentions never mean unbranched."""
    text = row["title"] + "\n" + row["body"]
    names = {s.rstrip(".") for m in evolution._BRANCH.findall(text) for s in m if s}
    unresolved = evolution._BRANCH.sub(" ", text)
    if re.search(r"分支|\bbranches?\b|\bbranch\b", unresolved, re.I):
        return None
    if len(names) == 1:
        name = names.pop()
        return name if name and len(name) <= 120 else None
    return None if names else ""


def denied(stage, text):
    """Qualify the same clause only: a negative release is not a failed test."""
    if stage not in _TERMS:
        return False
    for part in re.split(r"[,，。;；!！\n]", text):
        if re.search(_TERMS[stage], part) and (
            _NEGATIVE.search(part) or _UNCERTAIN.search(part) or _PENDING.search(part)
        ):
            return True
    return False


def direct(row):
    """Only direct, scoped assertions. Formal records alone can certify releases."""
    if row["strength"] != 3 or row["decision"] == "reject" or row["kind"] not in ("decision", "fact", "event"):
        return ""
    body = unicodedata.normalize("NFKC", row["body"]).strip()
    text = row["title"] + "\n" + body
    if len(body) > 300 or _UNCERTAIN.search(text) or automatic._TENTATIVE.search(text):
        return ""
    if _PILOT.search(body) and (row["kind"] == "decision" or _DECIDED.search(body)):
        if not denied("decided", text) and not re.search(
            "才|之后|以后|条件|待.*再|通过后|之前|曾经|原先|方案作废|撤销|取消|暂缓|未定|不在|不再在", text
        ):
            return "decided"
    stages = [s for s, phrase in _OUTCOME.items() if phrase.search(body) and not denied(s, text)]
    return stages[0] if len(stages) == 1 else ""


def receipt(db, who, row):
    if has_table(db, "memory_events"):
        import memory_events

        event = memory_events.lookup(db, who, row["id"], row["revision"])
        if event and memory_events.current(db, who, event):
            return event
    return {}


def item(db, who, row, stage, branch, *, formal=None):
    event = receipt(db, who, row)
    certainty = formal["certainty"] if formal else "reported"
    if not formal and stage == "decided":
        if event.get("source") == "studio" and _DECIDED.search(row["body"]):
            certainty = "confirmed"
        if event.get("source") == "learning" and has_table(db, "learn_events") and db.execute(
            """SELECT 1 FROM learn_events WHERE project=? AND owner=? AND note=? AND revision=?
               AND id=? AND client=? AND origin='user' AND channel IN ('codex','hermes')
               AND op IN ('confirm','correct') AND body=? AND status IN ('added','updated','restored')""",
            (*who, row["id"], row["revision"], event["source_event"], event["client"], row["body"]),
        ).fetchone():
            certainty = "confirmed"
    return dict(id=row["id"], revision=row["revision"], updated=row["updated"], client=row["client"],
                stage=stage, branch=branch, certainty=certainty,
                evidence=formal["evidence"] if formal else row["body"],
                source=event.get("source", "unknown"), event=event.get("id"), occurred=event.get("occurred"))


def visible_scope(db, actor):
    who = actor["project"], actor["user"]
    gate = automatic.ContextGate(db, "", {})
    weights = evolution.hints(db, actor)
    where = "n.project=? AND n.owner=? AND n.scope='private' AND n.status='active'"
    hidden = evolution.projection_exclusions(db, who)
    hidden.update(uid for uid, weight in weights.items() if weight <= 0)
    if hidden:
        where += " AND n.id NOT IN (SELECT value FROM json_each(?))"
        who = (*who, json.dumps(sorted(hidden)))
    clause, args = gate.scope((where, who))
    return gate, clause, args, weights


def formal_pool(db, scope, topic=None, branch=None):
    """Read current formal revisions once, retaining disputed IDs for review."""
    gate, clause, args, weights = scope
    sql = """SELECT n.*,p.payload FROM project_records p CROSS JOIN notes n
        ON p.note=n.id AND p.revision=n.revision WHERE """ + clause
    for field, value in (("topic", topic), ("branch", branch)):
        if value is not None:
            sql += f" AND json_extract(p.payload,'$.{field}')=?"
            args = (*args, value)
    with local_scan():
        for row in db.execute(sql + " ORDER BY n.updated DESC,n.id DESC", args):
            record = json.loads(row["payload"])
            stated = branch_of(dict(title=row["title"], body=row["body"] + "\n" + record["evidence"]))
            if stated is None or stated and stated != record["branch"]:
                continue
            if (weights.get(row["id"], 1) > 0 and automatic.may_inject(row, record)
                    and not automatic._TENTATIVE.search(row["title"] + "\n" + row["body"])):
                yield row, record, gate._disputed(row, record)


def formal_rows(db, actor, topic, branch):
    if authorized(db, actor):
        for row, record, disputed in formal_pool(db, visible_scope(db, actor), topic, branch):
            if not disputed:
                yield row, record


def _milestone_denied(stage, text, sources):
    if denied(stage, text):
        return True
    if stage in ("released", "accepted") and re.search(
        r"(?m)^(?:状态[：:]?)?(?:计划中|待定|待确认|未确定|不确定|未知|待核实|无证据)[。.!！ ]*$", sources
    ):
        return True
    if stage == "released":
        if re.search("测试环境|预发布环境|测试服|预演环境", sources):
            return not re.search("生产环境|正式环境|生产回执", sources)
        if re.search("试运行|试点|测试|回归|联调|预演", sources):
            return not re.search(r"上线|投产|生产回执|正式环境|(?<!预)发布|(?i:\breleased?\b)", sources)
    if stage == "accepted" and re.search("试运行|试点|测试|回归|联调|预演", sources):
        return "验收" not in sources
    return False


def _later_release(claim, barriers):
    # A previous test saying “not live yet” must not overrule a later
    # owner-confirmed production receipt. Equal/ambiguous times stay unknown.
    if (claim["stage"] != "released" or claim["certainty"] != "confirmed"
            or not _PRODUCTION.search(claim["evidence"])):
        return False
    try:
        timestamp = datetime.fromisoformat(claim["updated"])
        return timestamp.tzinfo is not None and all(
            timestamp > datetime.fromisoformat(value) for value in barriers
        )
    except (TypeError, ValueError):
        return False


def milestones(db, who, formal, branch):
    blocked = {}
    claims = []
    for row, record in formal:
        stage = record["stage"]
        text = "\n".join((row["title"], row["body"], record["evidence"]))
        if denied("released", text):
            blocked.setdefault("released", set()).add(row["updated"])
        if stage in STAGES:
            sources = row["body"] + "\n" + record["evidence"]
            if _milestone_denied(stage, text, sources):
                blocked.setdefault(stage, set()).add(row["updated"])
                continue
            claims.append(item(db, who, row, stage, branch, formal=record))
    return claims, blocked


def project(db, actor, encoder, topic, branch):
    import project_discovery

    stages = {stage: [] for stage in STAGES}
    data = dict(topic=topic, branch=branch, stages=stages, release="unknown", release_note="尚无上线证据", items=[])
    if not authorized(db, actor):
        return data
    who = actor["project"], actor["user"]
    formal = list(formal_rows(db, actor, topic, branch))
    claims, blocked = milestones(db, who, formal, branch)
    if not formal:
        for group in project_discovery.groups(db, actor, encoder, topic=topic, direct_only=True):
            for link in group["links"]:
                if link["branch"] != branch or not link["direct"]:
                    continue
                row = db.execute("""SELECT * FROM notes WHERE id=? AND revision=? AND project=? AND owner=?
                                    AND status='active' AND scope='private'""",
                                 (link["id"], link["revision"], *who)).fetchone()
                if row:
                    claims.append(item(db, who, row, link["direct"], branch))
    for claim in claims:
        barriers = blocked.get(claim["stage"])
        if not barriers or _later_release(claim, barriers):
            stages[claim["stage"]].append(claim)
            data["items"].append(claim)
    if stages["released"]:
        data["release"] = stages["released"][0]["certainty"]
        data["release_note"] = "本人确认已上线" if data["release"] == "confirmed" else "有上线记录，待本人确认"
    elif "released" in blocked and any(record["stage"] == "released" for _, record in formal):
        data["release_note"] = "上线记录含否定或条件，需核对"
    return data


def affected(db, actor, after=0, *, limit=100):
    """Invalidation hints only. Refresh content through current authorization."""
    result = dict(cursor=after, items=[])
    if not authorized(db, actor) or not has_table(db, "memory_events"):
        return result
    import memory_events

    who = actor["project"], actor["user"]
    managed = has_table(db, "managed_refs") and has_table(db, "managed_tasks")
    for event in memory_events.changes(db, who, after, limit=limit):
        uid = event["note"]
        deps = {r[0] for r in db.execute("""
            SELECT target FROM evolution_edges WHERE project=? AND owner=? AND source=?
            UNION SELECT source FROM evolution_edges WHERE project=? AND owner=? AND target=?
            UNION SELECT peer FROM evolution_events WHERE project=? AND owner=? AND note=? AND peer IS NOT NULL
            UNION SELECT note FROM evolution_events WHERE project=? AND owner=? AND peer=?""", (*who, uid) * 4)}
        if managed:
            deps.update(r[0] for r in db.execute("""
                SELECT DISTINCT b.note FROM managed_refs a
                JOIN managed_tasks t ON t.job=a.job AND t.project=? AND t.owner=?
                JOIN managed_refs b ON b.job=t.job AND b.note<>a.note WHERE a.note=?""", (*who, uid)))
        result["cursor"] = event["seq"]
        result["items"].append(dict(seq=event["seq"], id=uid, revision=event["revision"],
            previous_revision=event["previous_revision"], action=event["action"],
            current=memory_events.current(db, who, event), dependencies=sorted(deps)))
    return result
