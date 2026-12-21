"""Local, opt-in project views. A link is never an assertion about release or ownership."""
from collections import defaultdict
from hashlib import sha256
import json
import re
import unicodedata
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

import automatic
import curator_recall
import project_briefs
import project_evidence
import project_links
import project_handover
from file_guard import local_scan
from ranking import normalize

SCHEMA = """
CREATE TABLE IF NOT EXISTS discovery_spaces(
 project TEXT NOT NULL, owner TEXT NOT NULL, PRIMARY KEY(project,owner)
);
CREATE TABLE IF NOT EXISTS discovery_index(
 project TEXT NOT NULL, owner TEXT NOT NULL, note TEXT PRIMARY KEY, revision INTEGER NOT NULL,
 topic TEXT NOT NULL, strength INTEGER NOT NULL, facet TEXT NOT NULL,
 decision TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS discovery_topics ON discovery_index(project,owner,topic);
CREATE TRIGGER IF NOT EXISTS discovery_forget AFTER DELETE ON members BEGIN
 DELETE FROM discovery_spaces WHERE project=OLD.project AND owner=OLD.user;
 DELETE FROM discovery_index WHERE project=OLD.project AND owner=OLD.user;
END;
CREATE TRIGGER IF NOT EXISTS discovery_delete AFTER DELETE ON notes BEGIN
 DELETE FROM discovery_index WHERE note=OLD.id;
END;
"""
# Only explicit, bounded names can anchor clusters. Product and platform names by
# themselves are not project identifiers. A profile slug alone is never proof.
NAME = r"[A-Za-z0-9\u3400-\u9fff][A-Za-z0-9\u3400-\u9fff_. +-]{1,35}?"
EXPLICIT = re.compile(r"(?:^|[，。\n ])(?:项目名?[:：]\s*|项目[「《])(" + NAME + r")(?:[」》,，。:：、/\n]|$)")
PREFIX = re.compile(r"^(?:我确认|记住[:：]?|关于|继续|更正[:：]?)?\s*(" + NAME + r")项目(?=[的已将需在先试联预决确敲分测回代又简别英也内部曾(：: ，。]|$)")
PRODUCT = re.compile(r"^([A-Za-z0-9\u3400-\u9fff][A-Za-z0-9\u3400-\u9fff +.-]{1,18}?(?:工作台|看板|知识库|排班系统|管理系统|工作流|训练平台|监控平台|质检系统|小程序|服务端|工具包|门户|网站))")
CODE = re.compile(r"^([A-Za-z][a-z0-9]+(?:[A-Z][A-Za-z0-9]+)+|[A-Za-z][a-zA-Z0-9]{1,17}[-_][A-Za-z0-9_-]{2,16})(?![\w-])", re.ASCII)
SKIP = re.compile(r"(?i)^(?:用户|所有|这个|本次|该|当前|其他|新建|我的|默认|相关|多个|不同|本地|已有|任何|全部|各个|一个|之前的|继续|后续|本机|开发|测试|文档|Apple|Apple Watch|Hermes|Codex|OpenViking|Obsidian|ChatGPT|AirPods|MacBook|GitHub|OpenAI|DeepSeek|JavaScript|iPhone|YouTube|WeChat|PowerPoint|OneDrive|macOS|SQLite|JSON|API|HTTP|localhost)$")
FACETS = (
    ("待办与问题", r"待办|待解决|下一步|尚未|未完成|故障|阻塞|待验证|排障"),
    ("决策与规则", r"决定|确认采用|要求|必须|禁止|规则|口径|偏好|规范|策略|约定"),
    ("进度与交接", r"交接|已完成|已上线|已部署|已发布|验收|回归|进度|通过测试"),
    ("架构与环境", r"架构|数据库|设备|接口|服务端|服务器|部署|客户端|模型|技术栈"),
    ("目标与范围", r"目标|计划|用途|负责|范围|需求"),
    ("人员与协作", r"成员|负责人|协作|分工|团队"),
)


def extract(row):
    title = unicodedata.normalize("NFKC", row["title"]).strip(" #`【】")
    body = unicodedata.normalize("NFKC", row["body"][:500])
    text = title + "\n" + body
    if automatic._TENTATIVE.search(title + "\n" + row["body"]) or not automatic.may_inject(row, None):
        return "", 0, ""
    names = {}
    for s in (title, body):
        for m in [PREFIX.match(s), *EXPLICIT.finditer(s)]:
            if m:
                name = m[1].strip()
                names[normalize(name)] = name
    strength = 3
    if not names:
        # A repeated named workflow can be a candidate, never a release or
        # ownership claim. Do not merge different workflows by a generic noun.
        workflow = re.match(r"^([一-龥]{2,6}?(?:纪要|日报|影子回放|新人培训|运营周报|训练题))", title)
        if workflow:
            names[normalize(workflow[1])] = workflow[1]
            strength = 1
    if not names:
        product = PRODUCT.match(title)
        code = CODE.match(title)
        if not (product or code):
            return "", 0, ""
        name = (product or code)[1].strip()
        names[normalize(name)] = name
        strength = 2 if product or "-" not in name and "_" not in name else 1
    if len(names) != 1:
        return "", 0, ""
    name = next(iter(names.values()))
    if (SKIP.fullmatch(name) or len(name) > 36 or name.isdigit()
            or re.search(r"用户|希望|要求|针对|处理|修改|需要|使用|所有|以及|各个|其他|个人|相关|和|与|^在|^对|^为|^从|^本次|^关于|^将|^请", name)
            or automatic._OVERRIDE.search(name)):
        return "", 0, ""
    if name.endswith("工作台") or re.match(r"^(?:修复|完成|更新|优化|开发|支持|新增|计划|讨论|调整)",name) or re.search(r"对比|迁移到|切换到|比较|与.{2,20}项目|和.{2,20}项目|不属于|无关", text):
        strength = 1
    facet = next((f for f, pattern in FACETS if re.search(pattern, text)), "背景与资料")
    return name, strength, facet


# Missing index rows are the durable work queue. A changed revision immediately
# stops matching even if the worker is offline. Never index an explicit dossier.
PENDING = """ FROM notes n JOIN discovery_spaces s ON s.project=n.project AND s.owner=n.owner
 JOIN members m ON m.project=n.project AND m.user=n.owner
 WHERE n.scope='private' AND n.status='active'
 AND NOT EXISTS (SELECT 1 FROM project_records p WHERE p.note=n.id AND p.revision=n.revision)
 AND NOT EXISTS (SELECT 1 FROM discovery_index d WHERE d.note=n.id AND d.revision=n.revision
 AND d.owner=n.owner AND d.project=n.project)"""


def _work_scope(db):
    # A standalone 1.5 Store may not have installed the 2.0 policy yet.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='automation_modes'").fetchone():
        return PENDING, "0"
    owner = " FROM automation_modes a WHERE a.project=n.project AND a.owner=n.owner"
    return (PENDING + " AND NOT EXISTS (SELECT 1" + owner + " AND a.mode='paused')"
            " AND NOT EXISTS(SELECT 1 FROM automation_holds h WHERE h.project=n.project AND h.owner=n.owner AND h.suspended=1)",
            "coalesce((SELECT a.generation" + owner + "),0)")


def tick(store):
    with store.db() as db:
        if not db.execute("SELECT 1 FROM discovery_spaces LIMIT 1").fetchone():
            return 0
        eligible, generation = _work_scope(db)
        rows = db.execute("SELECT n.*," + generation + " AS generation" + eligible
                          + " ORDER BY n.rowid LIMIT 64").fetchall()
        import draft_review
        anchors = draft_review.anchors(db, rows)
    if not rows:
        return 0
    with local_scan():
        def classify(r):
            if r["id"] in anchors:
                return anchors[r["id"]], 3, "项目需求"
            return extract(r)
        batch = [(*classify(r), r["id"], r["revision"], r["project"], r["owner"], r["generation"])
                 for r in rows]
    with store.db(True) as db:
        # Pause, re-enable, or any policy change invalidates an in-flight scan.
        eligible, generation = _work_scope(db)
        return db.executemany("""INSERT INTO discovery_index
           (project,owner,note,revision,topic,strength,facet)
           SELECT n.project,n.owner,n.id,n.revision,?,?,?""" + eligible +
           " AND n.id=? AND n.revision=? AND n.project=? AND n.owner=? AND " + generation + """=?
           ON CONFLICT(note) DO UPDATE SET revision=excluded.revision,topic=excluded.topic,
              strength=excluded.strength,facet=excluded.facet,
              decision=CASE WHEN discovery_index.decision='reject' THEN 'reject' ELSE '' END
           WHERE discovery_index.project=excluded.project AND discovery_index.owner=excluded.owner""", batch).rowcount


def enabled(db, who):
    return bool(db.execute("""SELECT 1 FROM discovery_spaces s JOIN members m
        ON s.project=m.project AND s.owner=m.user WHERE s.project=? AND s.owner=?""", who).fetchone())


def corroborated(db, rows, encoder, *, pairs=None):
    """Require another distinct title AND body. Reuse current local title vectors,
    not stale embeddings or a cloud request. Bounded comparisons per source."""
    supported = set()
    if not encoder or len(rows) < 2:
        return supported
    anchors = []
    for r in rows:
        raw = db.execute("""SELECT substr(v,1,?) FROM indexdb.vectors
            WHERE id=? AND rev=? AND model=?""",
            (encoder.dims * 4, r["id"], r["revision"], encoder.key)).fetchone()
        if not raw or len(raw[0]) != encoder.dims * 4:
            continue
        v = np.frombuffer(raw[0], dtype="<f4")
        title, body = normalize(r["title"]), normalize(r["body"])
        for uid, t, b, other in anchors:
            if t != title and b != body and float(v @ other) >= .72:
                supported.update((uid, r["id"]))
                if pairs is not None:
                    pairs.append((uid, r["id"]))
        if len(anchors) < 64:
            anchors.append((r["id"], title, body, v))
    return supported


def groups(db, actor, encoder, *, topic=None, direct_only=False, _scope=None, _formal=None, _rows=None):
    who = actor["project"], actor["user"]
    if not project_evidence.authorized(db, actor) or not enabled(db, who):
        return []
    scope = _scope or project_evidence.visible_scope(db, actor)
    gate, clause, args, weights = scope
    by_name = defaultdict(list)
    sql = """SELECT n.*,d.topic,d.strength,d.facet,d.decision FROM discovery_index d
        JOIN notes n ON n.id=d.note AND n.revision=d.revision AND n.owner=d.owner AND n.project=d.project
        WHERE NOT EXISTS (SELECT 1 FROM project_records p
        WHERE p.note=n.id AND p.revision=n.revision) AND """ + clause
    visible = []
    formal_by_key = defaultdict(list)
    if direct_only:
        sql += " AND d.strength=3 AND d.decision<>'reject'"
    target = topic
    with local_scan():
        for row in db.execute(sql + " ORDER BY n.updated DESC,n.id", args):
            if direct_only and target is not None and row["topic"] != target:
                continue
            if (weights.get(row["id"], 1) <= 0 or not automatic.may_inject(row, None)
                    or automatic._TENTATIVE.search(row["title"] + "\n" + row["body"])
                    or gate._disputed(row, {})):
                continue
            visible.append(row)
            if _rows is not None:
                _rows[row['id']] = row
        proposals = {}
        if not direct_only:
            pool = _formal if _formal is not None else list(project_evidence.formal_pool(db, scope))
            for entry in pool:
                record = entry[1]
                formal_by_key[record["topic"], record["branch"]].append(entry)
            anchors = [dict(row, strength=3, decision="", topic=rec["topic"], formal_branch=rec["branch"])
                       for row, rec, disputed in pool if not disputed]
            proposals = project_links.proposals(db, who, visible + anchors, weights)
    for row in visible:
        proposal = proposals.get(row["id"])
        if proposal:
            # An owner decision binds both revisions. Loss of the anchor,
            # rejection or a different association can never reuse it.
            state = row["decision"]
            if state != "reject":
                state = "accept" if state == "accept:" + proposal["binding"] else ""
            row = dict(row, topic=proposal["topic"], decision=state, strength=1,
                       facet=row["facet"] or "背景与资料")
        elif row["decision"].startswith("accept:"):
            continue
        key = row["topic"]
        if not key or direct_only and target is not None and key != target:
            continue
        by_name[key].append(row)
    result, pairs = [], []
    import draft_review
    anchors = draft_review.anchors(db, visible)
    for rows in by_name.values():
        strong = [r for r in rows if r["strength"] >= 2 and r["decision"] != "reject"]
        branches = {r["id"]: project_evidence.branch_of(r) for r in rows}
        # Never let a different branch supply the second vote or enter a
        # project-wide brief. Branch evidence is selected explicitly below.
        supported = set() if direct_only else corroborated(
            db, [r for r in strong if branches[r["id"]] == ""], encoder, pairs=pairs
        )
        if not direct_only:
            approved = defaultdict(list)
            for r in strong:
                branch = branches[r["id"]]
                if branch and r["decision"] == "accept":
                    approved[branch].append(r)
            for selected in approved.values():
                corroborated(db, selected, encoder, pairs=pairs)
        if (len(rows) < 2 and rows[0]["strength"] < 3 and not rows[0]["decision"]
                and rows[0]["id"] not in proposals):
            continue
        links = []
        for r in rows:
            proposal = proposals.get(r["id"])
            verified = not direct_only and anchors.get(r["id"]) == r["topic"] and not branches[r["id"]]
            state = r["decision"] or ("auto" if verified or r["id"] in supported else "pending")
            if proposal:
                reason = proposal["reason"]
            elif verified:
                reason = "已核对来源工作目录与项目主题"
            elif r["id"] in supported:
                reason = "同名且标题向量相近"
            else:
                reason = {1: "名称或范围待核对", 2: "标题含项目标识", 3: "明确提及项目名"}[r["strength"]]
            links.append(dict(id=r["id"], revision=r["revision"], title=r["title"], updated=r["updated"],
                              facet=r["facet"], state=state, client=r["client"],
                              branch=branches[r["id"]], direct=project_evidence.direct(r),
                              support=proposal["support"] if proposal else None,
                              alias=proposal["alias"] if proposal and state == "accept" else "",
                              binding=proposal["binding"] if proposal else "",
                              reason=reason))
        if not direct_only:
            project_handover.screen_links(rows, links, formal_by_key)
        result.append(dict(topic=rows[0]["topic"], links=links,
                           active=sum(l["branch"] == "" and l["state"] in ("auto","accept") for l in links)))
    if pairs:
        project_links.extend(db, who, visible, weights, result, pairs, proposals)
        lookup = {r["id"]: r for r in visible}
        for group in result:
            links = group["links"]
            if any(l.get("anchors") and l["state"] == "accept" for l in links):
                # A newly approved source can itself contradict another record.
                selected = [lookup[l["id"]] for l in links]
                project_handover.screen_links(selected, links, formal_by_key, topic=group["topic"])
                group["active"] = sum(l["branch"] == "" and l["state"] in ("auto", "accept") for l in links)
    if not direct_only and curator_recall.requested():
        curator_recall.merge(db, who, scope, result,
                             _rows if _rows is not None else {r["id"]: r for r in visible}, formal_by_key)
    return sorted((g for g in result if target is None or g["topic"] == target),
                  key=lambda g: (-g["active"], g["topic"]))


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    op: Literal["overview", "enable", "disable", "accept", "reject", "reset", "brief_on", "brief_off",
                "handover", "impact"]
    branch: str = Field(default="", max_length=120)
    id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    topic: str = Field(default="", max_length=80)
    provider: Literal["astra","flash"] = "astra"
    version: str = Field(default="", max_length=64)
    ids: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def check_selector(self):
        if self.op in ("handover", "impact"):
            selector = "topic" if self.op == "handover" else "id"
            if not getattr(self, selector) or self.model_fields_set - {"op", selector, "branch"}:
                raise ValueError("请仅提供对应的查询对象和分支")
            for value in (self.topic, self.branch):
                if value != value.strip() or not value.isprintable():
                    raise ValueError("项目或分支名称无效")
        elif self.model_fields_set & {"id", "branch"}:
            raise ValueError("该操作不接受实体或分支")
        return self


def overview(db, actor, encoder, providers, *, queue=None):
    who = actor["project"], actor["user"]
    active = enabled(db, who)
    with curator_recall.reading():
        selected, panels = project_handover.snapshot(db, actor, encoder) if active else ([], {})
    for group in selected:
        group["handover"] = panels.pop(group["topic"], project_handover.empty())
    selected.extend(dict(topic=name, links=[], active=0, handover=panel)
                    for name, panel in panels.items() if any(panel.values()))
    data = dict(enabled=active, groups=selected,
                pending=db.execute("SELECT count(*)" + PENDING + " AND n.project=? AND n.owner=?", who).fetchone()[0])
    project_briefs.describe(db, who, data, providers or {})
    if active and queue and actor["access"] == "studio" and actor["private"]:
        import astra_knowledge
        import astra_register
        astra_register.present(db, who, queue, data)
        private = astra_knowledge.current(db, who, queue)
        if private and not private.get("building") and (private.get("profiles") or private.get("proposals")):
            # Private archives never enter the formal groups, model summaries
            # or the handover path. Evidence is opened by its exact revision.
            data["archives"] = private["profiles"]
            import semantic_store
            data["semantics"] = semantic_store.view(db, who, queue, private)
    if data["groups"] and actor["access"] == "studio":
        import evolution

        by_source = {}
        for job, effect in evolution.reviewed(db, actor, queue).items():
            for ref in effect["refs"]:
                by_source.setdefault((ref["id"], ref["revision"]), {})[job] = effect
        for group in data["groups"]:
            selected = {}
            for link in group["links"]:
                if link["state"] != "reject":
                    selected.update(by_source.get((link["id"], link["revision"]), {}))
            group["reviewed"] = list(selected.values())
    data["version"] = sha256(json.dumps([who,data], sort_keys=True).encode()).hexdigest()
    return data


def manage(store, actor, cmd, providers=None, *, queue=None):
    who = actor["project"], actor["user"]
    if not actor["private"] or actor["access"] != "studio":
        raise PermissionError("仅限本人私人空间")
    reading = cmd.op in ("overview", "handover", "impact")
    with store.db(not reading) as db:
        if reading:
            db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM members WHERE project=? AND user=?", who).fetchone():
            raise PermissionError("空间不可用")
        if cmd.op in ("handover", "impact"):
            if not actor.get("id") or not project_evidence.authorized(db, actor):
                raise PermissionError("私人空间授权已失效")
            if cmd.op == "handover":
                return {"handover": handover(db, actor, store.encoder, cmd.topic, branch=cmd.branch)}
            return {"relations": entity_impact(db, actor, store.encoder, cmd.id, branch=cmd.branch)}
        view = overview(db, actor, store.encoder, providers, queue=queue)
        if cmd.op == "overview":
            return view
        if cmd.version != view["version"]:
            raise ValueError("项目来源已变化，请刷新后核对")
        if cmd.op in ("brief_on", "brief_off"):
            project_briefs.configure(db, who, view, cmd, providers or {})
        elif cmd.op == "enable":
            db.execute("INSERT OR IGNORE INTO discovery_spaces VALUES(?,?)", who)
        elif cmd.op == "disable":
            db.execute("DELETE FROM discovery_spaces WHERE project=? AND owner=?", who)
        else:
            visible = {l["id"]: l for g in view["groups"] for l in g["links"]}
            if not cmd.ids or not set(cmd.ids) <= visible.keys():
                raise PermissionError("关联已不可用")
            updates = []
            for uid in cmd.ids:
                link = visible[uid]
                if link.get("derived"):
                    raise ValueError("自动归档关联请在自动归库中按来源版本移出或恢复。")
                if cmd.op == "accept" and link["state"] == "reject":
                    raise ValueError("请先撤销排除决定")
                decision = "" if cmd.op == "reset" else cmd.op
                if decision == "accept" and link["binding"]:
                    decision += ":" + link["binding"]
                updates.append((decision, *who, uid, link["revision"]))
            db.executemany("""UPDATE discovery_index SET decision=? WHERE project=? AND owner=?
                           AND note=? AND revision=?""", updates)
        return overview(db, actor, store.encoder, providers, queue=queue)


def context(db, actor, encoder, topic, points=None):
    with curator_recall.reading(topic):
        selected = groups(db, actor, encoder, topic=topic)
    for group in selected:
        if points is not None:
            who = actor["project"], actor["user"]
            row = project_briefs.record(db, who, normalize(topic))
            points.extend(project_briefs.valid_points(row, group))
        for link in group["links"]:
            if _usable(link):
                row = db.execute("SELECT * FROM notes WHERE id=? AND revision=?",
                                 (link["id"], link["revision"])).fetchone()
                if row:
                    yield row, link["facet"]


def resolve(db, actor, encoder, query):
    """A canonical visible topic, empty for ambiguity, None for no named cue."""
    if not project_evidence.authorized(db, actor):
        return None
    who = actor["project"], actor["user"]
    normalized = normalize(query)

    def named(value):
        return value and re.search(r"(?<![a-z0-9_-])" + re.escape(normalize(value))
                                   + r"(?![a-z0-9_-])", normalized)

    candidates = {}
    for name, branch in db.execute("""SELECT DISTINCT json_extract(p.payload,'$.topic'),
            json_extract(p.payload,'$.branch') FROM project_records p
            JOIN notes n ON n.id=p.note AND n.revision=p.revision
            WHERE n.project=? AND n.owner=? AND n.scope='private' AND n.status='active'""", who):
        if named(name) and next(project_evidence.formal_rows(db, actor, name, branch), None):
            candidates[name] = name
    if enabled(db, who):
        matches = any(named(name) or approved for name, approved in db.execute(
            """SELECT DISTINCT topic,decision LIKE 'accept:%' FROM discovery_index
               WHERE project=? AND owner=? AND (topic<>'' OR decision LIKE 'accept:%')""", who))
        if matches:
            for group in groups(db, actor, encoder):
                name = group["topic"]
                if named(name) or any(link["branch"] == "" and named(link["alias"]) for link in group["links"]):
                    candidates[name] = name
    if len(candidates) > 1:
        return ""
    return next(iter(candidates.values()), None)


def resume(db, actor, encoder, query):
    """None leaves normal search alone. An empty set means no approved links."""
    if not actor["private"] or not re.search(r"继续|接手|接着|进度|交接|恢复开发|resume|continue", query, re.I):
        return None
    who = actor["project"], actor["user"]
    if not enabled(db, who):
        return None
    topic = resolve(db, actor, encoder, query)
    if topic is None:
        return None
    if not topic:
        return set()
    # Explicit milestones/branches take precedence over a derived unbranched topic.
    if db.execute("""SELECT 1 FROM project_records p JOIN notes n ON p.note=n.id AND p.revision=n.revision
        WHERE n.project=? AND n.owner=? AND n.status='active' AND n.scope='private'
        AND json_extract(p.payload,'$.topic')=? LIMIT 1""", (*who, topic)).fetchone():
        return None
    matches = groups(db, actor, encoder, topic=topic)
    if not matches:
        return None
    return {link["id"] for link in matches[0]["links"] if _usable(link)}


def _usable(link):
    return link["branch"] == "" and (link["state"] in ("auto", "accept") or bool(link["direct"]))


def evidence(db, actor, encoder, topic, *, branch=""):
    """Current stage evidence, independent of any embedding or model claim."""
    return project_evidence.project(db, actor, encoder, topic, branch)


def affected(db, actor, after=0, *, limit=100):
    return project_evidence.affected(db, actor, after, limit=limit)


def handover(db, actor, encoder, topic, *, branch=""):
    """Private live handover. Empty branch never means all branches."""
    if not isinstance(topic, str) or not topic.strip() or not isinstance(branch, str):
        return project_handover.empty()
    with curator_recall.reading(topic):
        _, panels = project_handover.snapshot(db, actor, encoder, topic=topic, branch=branch)
    return panels.get(topic, project_handover.empty())


def entity_impact(db, actor, encoder, entity_id, *, branch=""):
    """Direct deployments and plans, followed by separately marked two-hop clues."""
    if not isinstance(entity_id, str) or not re.fullmatch(r"[0-9a-f]{32}", entity_id) or not isinstance(branch, str):
        return []
    _, panels = project_handover.snapshot(db, actor, encoder, branch=branch, impact=entity_id)
    direct = [dict(topic=name, **edge) for name, panel in panels.items()
              for edge in panel["relations"] if edge["target"] == entity_id
              and edge["kind"] in ("deployed_on", "planned_on")]
    return direct + list(project_handover.indirect(panels, entity_id, branch))
