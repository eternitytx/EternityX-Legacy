"""Revision-scoped, local memory evolution. Callers own authentication and transactions."""

from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import unicodedata
from uuid import uuid4
from zoneinfo import ZoneInfo

import review

SCHEMA = """
CREATE TABLE IF NOT EXISTS evolution_life(
 project TEXT NOT NULL, owner TEXT NOT NULL, note TEXT NOT NULL, revision INTEGER NOT NULL,
 policy TEXT NOT NULL, head TEXT, PRIMARY KEY(project,owner,note)
);
CREATE TABLE IF NOT EXISTS evolution_events(
 id TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL, op TEXT NOT NULL,
 note TEXT NOT NULL, revision INTEGER NOT NULL, peer TEXT, peer_revision INTEGER,
 previous TEXT, prior TEXT, outcome TEXT, at TEXT NOT NULL, undone TEXT
);
CREATE INDEX IF NOT EXISTS evolution_history ON evolution_events(project,owner,op,undone);
CREATE TABLE IF NOT EXISTS evolution_edges(
 project TEXT NOT NULL, owner TEXT NOT NULL, id TEXT NOT NULL,
 source TEXT NOT NULL, source_revision INTEGER NOT NULL,
 target TEXT NOT NULL, target_revision INTEGER NOT NULL,
 kind TEXT NOT NULL, status TEXT NOT NULL, evidence TEXT NOT NULL, discovered TEXT NOT NULL,
 PRIMARY KEY(project,owner,id)
);
CREATE INDEX IF NOT EXISTS evolution_source ON evolution_edges(project,owner,source);
CREATE INDEX IF NOT EXISTS evolution_target ON evolution_edges(project,owner,target);
CREATE TRIGGER IF NOT EXISTS evolution_forget AFTER DELETE ON members BEGIN
 DELETE FROM evolution_life WHERE project=OLD.project AND owner=OLD.user;
 DELETE FROM evolution_events WHERE project=OLD.project AND owner=OLD.user;
 DELETE FROM evolution_edges WHERE project=OLD.project AND owner=OLD.user;
END;
"""

ZONE = ZoneInfo("Asia/Shanghai")
WEIGHT = {"L0": 1.2, "L1": 1.1, "L2": 1.0, "L3": 0.9, "L4": 0.75}
IDENTITY = re.compile(r"真实姓名|本人身份|我的名字|我的姓名|用户的?姓名|用户叫|用户身份|姓名[：:]|身份[：:]|(?:^|[。\n])(?:我叫|我是|本人叫)")
DECISION = re.compile(r"(?:^|[。\n])(?:已决定|决定(?:[：:]|采用|使用|将)|最终决定|已确认采用|决策[：:])")
START = re.compile(r"(?:生效日期|生效日|生效时间|有效期自)[：: ]*(\d{4}-\d{2}-\d{2})(?!\d)")
DEADLINE = re.compile(r"(?:有效至|有效期至|截止到?|到期日)[：: ]*(\d{4}-\d{2}-\d{2})(?!\d)")
FIELDS = {
    "overview": (), "scan": (), "layer": ("id", "revision", "layer"),
    "resolve": ("id", "winner"), "undo": ("id",), "impact": ("id",),
}
ERROR = "记录、依据或处理状态已变化，请刷新后核对。"


def _now():
    return datetime.now(timezone.utc)


def _time(value):
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def _require(ok):
    if not ok:
        raise ValueError(ERROR)


def _identity(actor):
    return actor["project"], actor["user"]


def _private(actor):
    return actor["access"] in ("studio", "read", "write") and actor["private"]


def _notes(db, who):
    # Store imports this module during schema initialization.
    import agent_tools

    rows = db.execute(
        """SELECT n.id,n.revision,n.title,n.body,n.kind,n.related,n.updated,p.payload
           FROM notes n LEFT JOIN project_records p ON p.note=n.id AND p.revision=n.revision
           WHERE n.project=? AND n.owner=? AND n.scope='private' AND n.status='active'
           ORDER BY n.updated DESC,n.id DESC""", who,
    )
    notes = {}
    for row in rows:
        n = dict(row)
        meta = json.loads(n.pop("payload") or "{}")
        text = n["title"] + "\n" + n["body"]
        material = text + "\n" + " ".join(meta.values())
        if agent_tools.protected(material):
            continue
        n.update(group=agent_tools.group(meta), stage=meta.get("stage", "unknown"),
                 certainty=meta.get("certainty", "reported"), evidence=meta.get("evidence", ""),
                 identity=bool(IDENTITY.search(text)), sensitive=agent_tools.sensitive(material),
                 related=json.loads(n["related"]))
        notes[n["id"]] = n
    return notes


def _boundary(text, pattern, offset):
    dates = {date for part in re.split(r"[。；;！!\n]", text)
             if not UNCERTAIN.search(part) and not re.search("取消|不再|尚未", part)
             for date in pattern.findall(part)}
    if len(dates) != 1:
        return None
    try:
        date = datetime.fromisoformat(dates.pop()).replace(tzinfo=ZONE) + timedelta(days=offset)
        return date.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _window(text):
    # Both accepted date forms require a literal ISO calendar date. In a
    # typical collection most mentions of 有效/截止 have no date at all.
    if "-" not in text or not (START.search(text) or DEADLINE.search(text)):
        return None, None
    starts = _boundary(text, START, 0)
    expires = _boundary(text, DEADLINE, 1)
    return (None, None) if starts and expires and starts >= expires else (starts, expires)


def _policy(n, layer=None):
    text = n["title"] + "\n" + n["body"]
    decision = n["kind"] == "decision" or n["stage"] == "decided" or DECISION.search(text)
    protected = bool(n["identity"] or decision or n["certainty"] == "confirmed")
    if n["identity"]:
        base, reason = "L0", "本人身份，禁止自动降级"
    elif decision:
        base, reason = "L1", "明确决定，保留至本人复核"
    elif n["kind"] in ("preference", "experience") or re.search("长期|始终|一律", text):
        base, reason = "L1", "长期偏好或经验"
    elif n["group"]:
        base, reason = "L2", "项目档案，阶段独立保存"
    elif re.search("本次会话|这次对话|仅本次|此刻|情景|当前会话", text):
        base, reason = "L4", "仅限当前情景"
    elif n["kind"] == "event" or re.search("临时|今天|本周|短期|暂时|待办|有效至", text):
        base, reason = "L3", "短期事件或临时事项"
    else:
        base, reason = "L2", "一般事实，等待更多使用依据"
    if layer:
        base, reason = layer, "本人指定层级"
    protected = protected or base == "L0"
    updated = _time(n["updated"])
    starts = expires = None
    if not protected:
        starts, expires = _window(text)
        if not expires and base in ("L3", "L4"):
            expires = max(updated, starts or updated) + timedelta(days=30 if base == "L3" else 3)
    return dict(layer=base, state="active", reason=reason, protected=protected,
                starts_at=starts.isoformat() if starts else None,
                expires_at=expires.isoformat() if expires else None, manual=bool(layer))


def _timed(policy, now):
    if policy.get("hold") or policy["protected"]:
        return policy
    if policy["expires_at"] and now >= _time(policy["expires_at"]):
        return dict(policy, state="expired", reason="已过有效期，原文保留")
    if policy["starts_at"] and now < _time(policy["starts_at"]):
        return dict(policy, state="pending", reason="尚未到明确生效日")
    if policy["state"] == "pending":
        return dict(policy, state="active", reason="已到明确生效日")
    return policy


def _usage(db, who, now):
    days = defaultdict(set)
    for at, hits in db.execute(
        """SELECT at,hits FROM calls WHERE project=? AND user=? AND at>=? AND at<=?
           ORDER BY at DESC LIMIT 2000""", (*who, (now - timedelta(days=30)).isoformat(), now.isoformat()),
    ):
        day = _time(at).astimezone(ZONE).date()
        for hit in json.loads(hits):
            days[hit["id"], hit["revision"]].add(day)
    return days


def _learn(n, old, days, now):
    if old["protected"] or old.get("hold"):
        return old
    policy = _timed(_policy(n, old["layer"] if old["manual"] else None), now)
    if policy["manual"] or policy["state"] != "active":
        return policy
    age = now - _time(n["updated"])
    if len(days) >= 3 and not policy["expires_at"] and policy["layer"] == "L2":
        return dict(policy, layer="L1", reason="近 30 天至少 3 个不同日期检索命中本版")
    if policy["layer"] == "L2" and age >= timedelta(days=90) and not days:
        return dict(policy, layer="L3", state="demoted", reason="90 天未更新且近 30 天没有命中，降权保留")
    return policy


def _lives(db, who, notes):
    stored = {r["note"]: r for r in db.execute(
        "SELECT * FROM evolution_life WHERE project=? AND owner=?", who
    )}
    lives = {}
    for uid, n in notes.items():
        row = stored.get(uid)
        if row and row["revision"] == n["revision"]:
            lives[uid] = (json.loads(row["policy"]), row["head"])
        else:
            lives[uid] = (_policy(n), None)
    return lives, stored


def _save(db, who, n, policy, head):
    db.execute(
        """INSERT OR REPLACE INTO evolution_life(project,owner,note,revision,policy,head)
           VALUES(?,?,?,?,?,?)""",
        (*who, n["id"], n["revision"], json.dumps(policy, ensure_ascii=False), head),
    )


def _set(db, who, n, before, policy, op, now):
    prior, previous = before
    uid = uuid4().hex
    db.execute(
        """INSERT INTO evolution_events(id,project,owner,op,note,revision,previous,prior,outcome,at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (uid, *who, op, n["id"], n["revision"], previous,
         json.dumps(prior), json.dumps(policy), now.isoformat()),
    )
    _save(db, who, n, policy, uid)
    return uid


def _edge(source, target, kind, status, evidence):
    pair = (source["id"], source["revision"], target["id"], target["revision"])
    key = hashlib.sha256(json.dumps((*pair, kind)).encode()).hexdigest()[:32]
    return dict(id=key, source=pair[0], source_revision=pair[1], target=pair[2],
                target_revision=pair[3], kind=kind, status=status, evidence=evidence)


REFERENCE = re.compile(r"(依赖于?|基于|引用|替代|取代|验证了?|受制于)[ ]*《([^《》\n]{1,100})》")
ATTRIBUTE = re.compile(
    r"([\w.-]{1,40}?)(?:的)?(版本号?|默认语言|状态|域名|路径|截止日|交付日|发布日|负责人)"
    r"(?:已)?(?:改为|更新为|切换为|是|为|[:：=])([\w./+-]{1,64})"
)
POLARITY = re.compile(r"([\w.-]{1,40}?)(?:已|设为|[:：])?(启用|禁用|开启|关闭|允许|禁止)")
UNCERTAIN = re.compile(r"是否|假如|如果|可能|建议|计划|暂不|暂定|不要|尚未|待定|未确认|[?？]|预计|考虑|并非|不再|"
                       r"未经(?:本人)?核实|猜测|推测|待核实|待确认|待核对|未验证|未证实")


def _claims(n):
    if n["kind"] == "preference":
        pref = review.preference(n["body"])
        if pref and n["stage"] == "unknown":
            yield pref
        return
    if n["stage"] not in ("unknown", "decided") or (
        n["stage"] != "decided" and n["kind"] not in ("fact", "decision")
    ):
        return
    claims = defaultdict(set)
    for statement in re.split(r"[。；;！!\n]", n["body"]):
        for subject, prop, value in review.claims(statement):
            claims[subject, prop].add(value)
        if UNCERTAIN.search(statement):
            continue
        compact = re.sub(r"\s+", "", statement).casefold()
        attribute = ATTRIBUTE.fullmatch(compact)
        if attribute:
            subject, prop, value = attribute.groups()
            if value not in ("未定", "待定", "未知", "待确认"):
                claims[subject, prop].add(value)
        match = POLARITY.fullmatch(compact)
        if match:
            subject, value = match.groups()
            prop = "许可" if value in ("允许", "禁止") else "开关"
            claims[subject, prop].add(value in ("启用", "开启", "允许"))
    for key, values in claims.items():
        if len(values) == 1:
            yield key, next(iter(values))


# Imported titles may be filenames, headings, or the first line of a note. Keep
# the matching terms transient: the graph stores rules and revision IDs only.
_TOPIC_DEGREE = 3
_GENERIC = frozenset("""
agent agents android api app apple application assistant background backup beta branch browser
build cache changes chat check client cloud code codex common config content core daily data
database debug default deploy desktop details docs download draft error example export feature
file final fix general github google guide history http https import index install ios issue
issues latest linux local login mac macos main manager markdown master meeting memory mobile
model module network note notes online openai owner patch plan preview private process product
progress project projects python readme release remote report review server service setup
shared status studio summary support system task tasks team test testing update updates user
version watch web window windows work workflow workspace
""".split())
_GENERIC_CN = re.compile(
    r"^(?:日常|本周|今日|每日|每周|最新|当前|通用|个人|系统|产品|功能|项目|工作|服务|业务|数据|"
    r"客户|用户|后台|前端|后端|开发|需求|问题|版本|更新|上线|测试|发布|部署|配置|维护|优化|"
    r"修复|说明|文档|记录|方案|计划|报告|会议|纪要|进展|总结|日报|周报|复盘|管理|历史|资料|"
    r"导入|备份|恢复|整理|环境|相关|工具|平台|模块|中心|应用|操作|安装|进度|项目背景|"
    r"完成|提交|执行|重启|自动|重新|新增|运行|日程|定时|排班|任务|本地|创建|启动|清理|"
    r"培训|知识库|工作台|看板|插件|助手|专题|课程|学习|内容|材料|检查|跟进|确认|切换|设计|流程|使用|所有|其他|下周|本月|下月|今天|明天|年度|介绍)+$"
)
_ATTRIBUTION = re.compile(
    r"姓名|负责人|归属|作者|所有者|同事|本人|参与人|用户身份|家庭|住址|联系人|账号|账户|"
    r"用户[ ：:]|同学|先生|女士|成员|提交人|撰写|经办|主导|负责|贡献者|员工|客户[ ：:]|"
    r"个人信息|隐私|已隐去|客户姓名|[＠@]|\b(?:owner|author|username|account)\b", re.I
)
# Parse an explicit Unicode name before the legacy ASCII shorthand, and
# consume a trailing 分支 before considering the bare dev/... form.
_BRANCH = re.compile(
    r"(?:分支|(?i:\bbranch\b))(?:[ \t]*[:：=][ \t]*|[ \t]+)"
    r"([\w.-]+(?:/[\w.-]+)*)(?=$|[ \t\n，。！？,;；!?])|"
    r"(?:分支|\bbranch\b)[ \t]*[:=]?[ \t]*([a-zA-Z0-9._/-]+)|"
    r"([a-zA-Z0-9._/-]{1,120})[ \t]*分支|"
    r"(?<![A-Za-z0-9_/])((?:feature|fix|hotfix|release|dev|codex)/[a-zA-Z0-9._/-]+)"
)
_LATIN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)*(?![A-Za-z0-9])")
_CN_NAME = re.compile(
    r"([\u4e00-\u9fff]{2,14}?(?:知识库|知识站|工作台|排班|看板|登记簿|管理器|助手|插件|"
    r"仪表盘|机器人|项目|计划|平台|系统|工具|应用|课程|专题|小程序|服务台|云盘|相册|输入法))"
)
_CONTEXT = re.compile(
    r"项目|产品|版本|功能|安装|更新|发布|部署|配置|接入|编译|构建|升级|回归|迁移|修复|适配|"
    r"接口|客户端|插件|固件|配对|续航|培训|知识库|知识站|应用|开发|测试|看板|排班|同步|路由|集成|模型|授权|备份|调试"
)
_TOPIC_REASONS = (
    "标题含相同的专有名称及项目语境，可能属于同一专题，待核对",
    "标题含相同的中文项目或专题短语，待核对",
    "标题含相同的复合名称或产品型号，待核对",
)


def _topic_terms(title):
    context = _CONTEXT.search(title)
    # A brand with a product-class suffix can be useful even if neither
    # component distinguishes the product alone.
    for name in re.findall(
        r"(?<![A-Za-z])([A-Z][a-zA-Z]{2,} +(?:Watch|Studio|Mini|Pro|Plus|Max))(?![A-Za-z])", title
    ):
        yield " ".join(name.casefold().split()), 2
    for match in _LATIN.finditer(title):
        token = match[0]
        word = token.casefold()
        if not 4 <= len(word) <= 35 or word in _GENERIC or re.fullmatch(
            r"(?:[a-f0-9]{8,}|[a-z]\d{3,}|(?:mem|chunk|build|test|version|release)[_-]?\d+)", word
        ):
            continue
        parts = re.split("[-_]", word)
        if len(parts) > 1 and all(p in _GENERIC or p.isdigit() for p in parts):
            continue
        if re.search("[a-z][A-Z]", token) or len(parts) > 1 or re.search(r"[a-z]{2,}\d", word):
            yield word, 2
        elif context and len(word) >= 5:
            yield word, 0
    for name in _CN_NAME.findall(title):
        if not _GENERIC_CN.fullmatch(name):
            yield name, 1
    for phrase in re.findall(r"[【《「]([\u4e00-\u9fff]{4,16})[】》」]", title):
        if not _GENERIC_CN.fullmatch(phrase):
            yield phrase, 1


def _topics(candidates, edges):
    buckets = defaultdict(list)
    for n in candidates:
        title = unicodedata.normalize("NFKC", n["title"])
        material = title + "\n" + unicodedata.normalize("NFKC", n["body"])
        if n["kind"] in ("entity", "preference") or _ATTRIBUTION.search(material):
            continue
        clean = _BRANCH.sub(" ", title)
        # Repeated spellings within one title count once, at their highest rank.
        for term, rank in dict(sorted(_topic_terms(clean))).items():
            buckets[n["context"], term].append((n, rank))

    # Prefer rare, specific terms. Adjacent entries in descending update order
    # suffice for a topical thread, even if hundreds of titles share one term.
    degree = defaultdict(int)
    pairs = {frozenset((e["source"], e["target"])) for e in edges.values()}
    for rows in sorted(buckets.values(), key=lambda group: (-max(r for _, r in group), len(group))):
        for (a, first), (b, second) in zip(rows, rows[1:]):
            rank = min(first, second)
            if rank == 0 and len(rows) > 20:
                continue
            left, right = a["id"], b["id"]
            pair = frozenset((left, right))
            if pair in pairs or max(degree[left], degree[right]) >= _TOPIC_DEGREE:
                continue
            edge = _edge(a, b, "same_topic", "inferred", _TOPIC_REASONS[rank])
            edges[edge["id"]] = edge
            pairs.add(pair)
            degree[left] += 1
            degree[right] += 1


def _discover(db, who, notes, lives, replaced):
    """Index exact signals, never all-pairs similarity. Candidate edges remain untrusted."""
    import project_evidence

    excluded, locked = _projection_guards(db, who)
    eligible, titles = {}, defaultdict(list)
    for uid, n in notes.items():
        if uid in excluded or uid in replaced or lives[uid][0]["state"] not in ("active", "demoted"):
            continue
        branch = project_evidence.branch_of(dict(title=n["title"], body=n["body"] + "\n" + n["evidence"]))
        if branch is None or branch and n["group"] and branch != n["group"][1]:
            continue
        # Plain captures have no project_records row. All indexes, including
        # first representatives for exact duplicates, must agree on the scope.
        context = n["group"], "" if n["group"] else branch
        eligible[uid] = dict(n, context=context)
        if uid not in locked and lives[uid][0]["layer"] != "L0" and not n["sensitive"]:
            titles[context, n["title"]].append(eligible[uid])
    edges = {}
    bodies, evidence, stages, facts = {}, {}, {}, {}
    candidates = []

    def add(a, b, kind, reason, status="inferred"):
        if a["id"] != b["id"] and a["context"] == b["context"]:
            edge = _edge(a, b, kind, status, reason)
            edges[edge["id"]] = edge

    for n in eligible.values():
        for target in n["related"]:
            if target in eligible:
                add(n, eligible[target], "related", "来源修订明确列出此关联", "explicit")
        if n["id"] in locked or lives[n["id"]][0]["layer"] == "L0" or n["sensitive"]:
            continue
        candidates.append(n)
        group, stage = n["context"], n["stage"]
        for clause in re.split(r"[。；;！!\n]", n["body"]):
            if UNCERTAIN.search(clause) or re.search("不|未|否认|取消", clause):
                continue
            for verb, title in REFERENCE.findall(clause):
                matches = titles[group, title]
                if len(matches) == 1:
                    kind = {"基于": "based_on", "引用": "cites", "替代": "possible_replacement",
                            "取代": "possible_replacement", "验证": "verifies", "验证了": "verifies"}
                    add(n, matches[0], kind.get(verb, "depends_on"), "正文提及同范围内唯一同名记录，待核对")
        body = (group, stage, review.normalized(n["body"]))
        add(n, bodies.setdefault(body, n), "duplicate", "同阶段正文一致，未自动合并")
        if n["evidence"]:
            key = (group, n["evidence"])
            add(n, evidence.setdefault(key, n), "same_evidence", "证据描述相同，不代表独立佐证")
        if n["group"] and stage not in ("unknown", "proposed"):
            key = (group, n["title"])
            previous = stages.get(key)
            if previous and previous["stage"] != stage:
                add(previous, n, "stage_context", "同标题不同阶段，不能互相证明")
            stages[key] = n
        for (subject, prop), value in _claims(n):
            key = (group, stage, subject, prop)
            # One current representative per property keeps ambiguous clusters linear.
            other, other_value = facts.setdefault(key, (n, value))
            if other_value != value:
                left, right = sorted((n, other), key=lambda item: item["id"])
                add(left, right, "conflict", f"同一对象的{prop}值不一致，需本人核对")
            elif other["id"] != n["id"]:
                add(n, other, "agrees", "同对象同属性的值一致，仍需核对")
    _topics(candidates, edges)
    return edges


def _sync_edges(db, who, edges, now):
    known = {row[0]: row[1] for row in db.execute(
        "SELECT id,discovered FROM evolution_edges WHERE project=? AND owner=?", who
    )}
    db.executemany("DELETE FROM evolution_edges WHERE project=? AND owner=? AND id=?",
                   ((*who, key) for key in known.keys() - edges.keys()))
    for key, edge in edges.items():
        edge["discovered"] = known.get(key, now.isoformat())
    db.executemany(
        """INSERT INTO evolution_edges(project,owner,id,source,source_revision,target,target_revision,
                                       kind,status,evidence,discovered) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        ((*who, key, e["source"], e["source_revision"], e["target"], e["target_revision"],
          e["kind"], e["status"], e["evidence"], e["discovered"])
         for key, e in edges.items() if key not in known),
    )


def _events(db, who, notes):
    result = []
    for r in db.execute(
        "SELECT * FROM evolution_events WHERE project=? AND owner=? ORDER BY rowid DESC", who
    ):
        if r["note"] not in notes or (r["peer"] and r["peer"] not in notes):
            continue
        item = {k: r[k] for k in ("id", "op", "note", "revision", "peer", "peer_revision", "at", "undone")}
        item["current"] = (
            notes[r["note"]]["revision"] == r["revision"]
            and (not r["peer"] or notes[r["peer"]]["revision"] == r["peer_revision"])
        )
        if r["prior"]:
            item.update(before=json.loads(r["prior"]), after=json.loads(r["outcome"]))
        result.append(item)
    return result


def _replaced(history):
    return {e["note"]: e for e in history if e["op"] == "resolve" and e["current"] and not e["undone"]}


def _can_undo(event, lives, replaced):
    if event["undone"] or not event["current"]:
        return False
    if event["op"] == "resolve":
        return event["peer"] not in replaced
    return lives[event["note"]][1] == event["id"] and event["note"] not in replaced


def _undo(db, who, notes, history, lives, replaced, uid, now):
    event = next((e for e in history if e["id"] == uid), None)
    _require(event and _can_undo(event, lives, replaced))
    if event["op"] != "resolve":
        previous = db.execute("SELECT previous FROM evolution_events WHERE id=?", (uid,)).fetchone()[0]
        policy = event["before"]
        if event["op"] == "scan":
            policy["hold"] = True
        _save(db, who, notes[event["note"]], policy, previous)
    db.execute("UPDATE evolution_events SET undone=? WHERE id=?", (now.isoformat(), uid))


def _resolve(db, who, notes, edges, payload, now):
    edge = edges.get(payload["id"])
    _require(edge and edge["kind"] == "conflict")
    winner = payload["winner"]
    _require(winner in (edge["source"], edge["target"]))
    loser = edge["target"] if edge["source"] == winner else edge["source"]
    uid = uuid4().hex
    db.execute(
        """INSERT INTO evolution_events(id,project,owner,op,note,revision,peer,peer_revision,at)
           VALUES(?,?,?,'resolve',?,?,?,?,?)""",
        (uid, *who, loser, notes[loser]["revision"], winner, notes[winner]["revision"], now.isoformat()),
    )
    return uid


def _overview(db, who, notes, lives, history, replaced, edges):
    times = dict(db.execute(
        "SELECT id,discovered FROM evolution_edges WHERE project=? AND owner=?", who
    ))
    for key, edge in edges.items():
        edge["discovered"] = times.get(key)
    for loser, event in replaced.items():
        e = _edge(notes[event["peer"]], notes[loser], "supersedes", "confirmed", "本人明确选择当前版本")
        e["discovered"] = event["at"]
        edges[e["id"]] = e
    conflicts = []
    for edge in edges.values():
        edge["trust"] = {"explicit": "recorded", "confirmed": "owner", "inferred": "unverified"}[edge["status"]]
        if edge["kind"] == "conflict":
            conflicts.append(dict(id=edge["id"], left=edge["source"], right=edge["target"],
                                  reason=edge["evidence"]))
    items = []
    for uid, n in notes.items():
        policy = lives[uid][0]
        item = dict(policy, id=uid, revision=n["revision"], updated=n["updated"],
                    stage=n["stage"], certainty=n["certainty"])
        if uid in replaced:
            item.update(state="superseded", successor=replaced[uid]["peer"], reason="本人已确认替代")
        items.append(item)
    for e in history:
        e["can_undo"] = _can_undo(e, lives, replaced)
    return dict(items=items, edges=list(edges.values()), conflicts=conflicts, history=history)


def _impact(uid, overview):
    """Walk incoming dependencies. An inferred hop taints the entire path."""
    incoming = defaultdict(list)
    for e in overview["edges"]:
        if e["kind"] != "same_topic":
            incoming[e["target"]].append(e)
    queue = deque([(uid, False, 0)])
    seen = {uid: False}
    impacts = {}
    while queue:
        target, weak, depth = queue.popleft()
        for edge in incoming[target]:
            source = edge["source"]
            inferred = weak or edge["status"] == "inferred"
            if source in seen and (not seen[source] or inferred):
                continue
            seen[source] = inferred
            impacts[source] = dict(id=source, via=target, edge=edge["id"], depth=depth + 1,
                                   needs_review=inferred)
            queue.append((source, inferred, depth + 1))
    return dict(id=uid, impacts=list(impacts.values()),
                edges=[e for e in overview["edges"] if uid in (e["source"], e["target"])])


def handle(db, actor, payload, *, queue=None):
    if actor["access"] != "studio" or not actor["private"]:
        raise PermissionError("仅限本人私人管理会话。")
    who = _identity(actor)
    if actor.get("id"):
        from agent_queue import authorized
        if not authorized(db, who, actor["id"]):
            raise PermissionError("私人会话已失效。")
    _require(isinstance(payload, dict) and isinstance(payload.get("op"), str))
    prefix, _, op = payload["op"].partition(".")
    _require(prefix == "evolution" and op in FIELDS and set(payload) == {"op", *FIELDS[op]})
    for key in FIELDS[op]:
        value = payload[key]
        if key == "revision":
            _require(type(value) is int and 0 < value < 2**63)
        elif key == "layer":
            _require(type(value) is str and value in WEIGHT)
        else:
            _require(type(value) is str and re.fullmatch("[0-9a-f]{32}", value))

    now = _now()
    notes = _notes(db, who)
    lives, stored = _lives(db, who, notes)
    history = _events(db, who, notes)
    replaced = _replaced(history)
    uid = payload.get("id")
    action = None
    if op == "scan":
        days = _usage(db, who, now)
        for key, n in notes.items():
            if key in replaced:
                continue
            old, head = lives[key]
            policy = _learn(n, old, days[key, n["revision"]], now)
            if old != policy:
                _set(db, who, n, lives[key], policy, op, now)
            elif key not in stored or stored[key]["revision"] != n["revision"]:
                _save(db, who, n, policy, None)
    elif op == "layer":
        _require(uid in notes and uid not in replaced and notes[uid]["revision"] == payload["revision"])
        old = lives[uid][0]
        layer = payload["layer"]
        _require(old["layer"] != "L0" and not (old["protected"] and layer in ("L3", "L4")))
        policy = _policy(notes[uid], layer)
        _require(old != policy)
        action = _set(db, who, notes[uid], lives[uid], policy, op, now)
    elif op == "resolve":
        effective = {k: (_timed(p, now), h) for k, (p, h) in lives.items()}
        action = _resolve(db, who, notes, _discover(db, who, notes, effective, replaced), payload, now)
    elif op == "undo":
        _undo(db, who, notes, history, lives, replaced, uid, now)
    elif op == "impact":
        _require(uid in notes)

    if op not in ("overview", "impact"):
        lives, stored = _lives(db, who, notes)
        history = _events(db, who, notes)
        replaced = _replaced(history)
    lives = {k: (_timed(p, now), h) for k, (p, h) in lives.items()}
    edges = _discover(db, who, notes, lives, replaced)
    if op not in ("overview", "impact"):
        _sync_edges(db, who, edges, now)
    overview = _overview(db, who, notes, lives, history, replaced, edges)
    if op == "impact":
        return _impact(uid, overview)
    if action:
        overview["action"] = action
    if actor.get("id"):
        _attach_reviews(overview, reviewed(db, actor, queue))
        if op in ("overview","scan") and who in getattr(queue, "_astra_indexes", {}):
            _semantic_overlay(db, who, queue, notes, overview)
    return overview


def _semantic_overlay(db, who, queue, notes, overview):
    """Owner-only evidence view after the graph computation, never a traversal input."""
    import astra_knowledge
    import semantic_store
    result = astra_knowledge.current(db, who, queue)
    if not result or result.get("building"):
        return
    labels = dict(method="可复用方法", deliverable="共同交付物", workflow="相同工作流程",
                  standard="相近规范", depends_on="依赖", member="归属线索", cluster="同一项目线索",
                  supplement="信息互补", reaffirm="独立重申", different="口径不同",
                  corrects="可能有修正", withdraws="可能已撤回")
    for item in semantic_store.view(db,who,queue,result)["items"]:
        if item["status"] not in ("accepted","pending"):
            continue
        a,b = item["refs"]
        if any(ref["id"] not in notes or notes[ref["id"]]["revision"] != ref["revision"] for ref in (a,b)):
            continue
        if item["lane"] == "fact" and notes[a["id"]]["group"] != notes[b["id"]]["group"]:
            continue
        approved = item["status"] == "accepted"
        kind = "semantic_dependency" if item["directed"] else "semantic_"+item["lane"]
        reason = labels[item["relation"]]
        if item["lane"] == "cross":
            reason += " · " + a["project"] + (" → " if item["directed"] else " ↔ ") + b["project"]
        elif item["topic"]:
            reason += " · " + item["topic"]
        reason += " · 仅采纳关联，原文不变" if approved else " · 待本人核对"
        edge = _edge(a,b,kind,"confirmed" if approved else "inferred",reason)
        edge.update(direction="directed" if item["directed"] else "undirected",
                    trust="owner" if approved else "unverified",
                    discovered=datetime.fromtimestamp(item["reviewed"],timezone.utc).isoformat()
                    if item["reviewed"] else None)
        overview["edges"].append(edge)


def _outside_window(db, actor, now):
    """Check explicit dates on current revisions even before the first maintenance scan.

    The term index narrows the read to rows with a possible boundary. Policy overrides
    (including undo holds) for this revision win. Never age an unscanned note solely
    because its text looks temporary.
    """
    rows = db.execute(
        """SELECT n.id,n.title,n.body,n.kind,p.payload FROM notes n
           LEFT JOIN project_records p ON p.note=n.id AND p.revision=n.revision
           WHERE n.project=? AND n.status='active' AND
            (n.scope='shared' OR (n.scope='private' AND n.owner=? AND ?=1))
            AND n.id IN (SELECT id FROM keywords WHERE keywords MATCH ?)
            AND NOT EXISTS (SELECT 1 FROM evolution_life l WHERE l.project=n.project
              AND l.owner=n.owner AND l.note=n.id AND l.revision=n.revision)""",
        (*_identity(actor), actor["private"], '"生效" OR "有效" OR "截止" OR "到期"'),
    )
    for uid, title, body, kind, raw in rows:
        text = title + "\n" + body
        if IDENTITY.search(text) or kind == "decision" or DECISION.search(text):
            continue
        meta = json.loads(raw) if raw else {}
        if meta.get("stage") == "decided" or meta.get("certainty") == "confirmed":
            continue
        starts, expires = _window(text)
        if (starts and now < starts) or (expires and now >= expires):
            yield uid


def hints(db, actor):
    """Weights and exclusions at the current revision, without a write or graph scan."""
    who = _identity(actor)
    now = _now()
    result = dict.fromkeys(_outside_window(db, actor, now), 0.0)
    if not _private(actor):
        return result
    for uid, raw in db.execute(
        """SELECT l.note,l.policy
           FROM evolution_life l JOIN notes n ON n.id=l.note AND n.revision=l.revision
           WHERE l.project=? AND l.owner=? AND n.project=l.project AND n.owner=l.owner
             AND n.scope='private' AND n.status='active'""", who,
    ):
        policy = _timed(json.loads(raw), now)
        state = policy["state"]
        if state in ("expired", "pending"):
            result[uid] = 0.0
        else:
            result[uid] = 0.6 if state == "demoted" else WEIGHT[policy["layer"]]
    for row in db.execute(
        """SELECT e.note FROM evolution_events e
           JOIN notes n ON n.id=e.note AND n.revision=e.revision
           JOIN notes p ON p.id=e.peer AND p.revision=e.peer_revision
           WHERE e.project=? AND e.owner=? AND e.op='resolve' AND e.undone IS NULL
             AND n.project=e.project AND n.owner=e.owner AND n.status='active' AND n.scope='private'
             AND p.project=e.project AND p.owner=e.owner AND p.status='active' AND p.scope='private'""",
        who,
    ):
        result[row[0]] = 0.0
    return result


def neighbors(db, actor, ids):
    """Only explicit, still-visible direct relations can expand ordinary retrieval."""
    if not _private(actor):
        return []
    requested = set(ids)
    if not requested:
        return []
    who = _identity(actor)
    weights = hints(db, actor)
    excluded = projection_exclusions(db, who)
    found = set()
    for source, target in db.execute(
        """SELECT e.source,e.target FROM evolution_edges e
           JOIN notes s ON s.id=e.source AND s.revision=e.source_revision
           JOIN notes t ON t.id=e.target AND t.revision=e.target_revision
           WHERE e.project=? AND e.owner=? AND e.status='explicit'
             AND s.project=e.project AND s.owner=e.owner AND s.status='active' AND s.scope='private'
             AND t.project=e.project AND t.owner=e.owner AND t.status='active' AND t.scope='private'""",
        who,
    ):
        if source in excluded or target in excluded:
            continue
        if weights.get(source, 1) and weights.get(target, 1):
            if source in requested:
                found.add(target)
            if target in requested:
                found.add(source)
    return sorted(found - requested)


def projection_exclusions(db, who):
    """Suppress automatic use while preserving manual access to original references."""
    hidden, locked = _projection_guards(db, who)
    return hidden | locked


def _projection_guards(db, who):
    import memory_events
    import project_evidence

    hidden = set()
    if project_evidence.has_table(db, "memory_events"):
        events = db.execute("""
            SELECT e.* FROM memory_events e JOIN notes n
              ON n.id=e.note AND n.revision=e.revision AND n.owner=e.owner AND n.project=e.project
            WHERE e.project=? AND e.owner=? AND e.source IN ('writer','learning')
              AND n.status='active' AND n.scope='private'""", who)
        for event in events:
            if not memory_events.source_live(db, who, dict(event)):
                hidden.add(event["note"])
    locked = set(row[0] for row in db.execute("""
        SELECT l.note FROM evolution_life l JOIN notes n
          ON n.id=l.note AND n.revision=l.revision AND n.project=l.project AND n.owner=l.owner
        WHERE l.project=? AND l.owner=? AND (json_extract(l.policy,'$.manual')
            OR json_extract(l.policy,'$.hold') OR json_extract(l.policy,'$.layer')='L0')""", who))
    if project_evidence.has_table(db, "atlas_entries") and project_evidence.has_table(db, "atlas_labels"):
        locked.update(row[0] for row in db.execute("""
            SELECT e.note FROM atlas_entries e JOIN notes n
              ON n.id=e.note AND n.revision=e.revision AND n.project=e.project AND n.owner=e.owner
            JOIN json_each(e.path) path JOIN atlas_labels l
              ON l.project=e.project AND l.owner=e.owner AND l.node=json_extract(path.value,'$[0]')
            WHERE e.project=? AND e.owner=? AND l.locked=1""", who))
    if project_evidence.has_table(db, "agent_private"):
        hidden.update(row[0] for row in db.execute(
            "SELECT note FROM agent_private WHERE project=? AND owner=?", who))
    return hidden, locked


def auto_locked(db, who, uid, revision):
    """A manual lifecycle choice or core identity requires owner review.

    Caller still checks its own grant, conflicts and live hints. L1 retention
    for ordinary decisions alone must not block a scoped, explicit correction.
    """
    row = db.execute("""
        SELECT n.title,n.body,l.policy FROM notes n
        JOIN members m ON m.project=n.project AND m.user=n.owner
        LEFT JOIN evolution_life l ON l.project=n.project AND l.owner=n.owner
               AND l.note=n.id AND l.revision=n.revision
        WHERE n.project=? AND n.owner=? AND n.id=? AND n.revision=?
          AND n.scope='private' AND n.status='active'""", (*who, uid, revision)).fetchone()
    if not row:
        return True
    policy = json.loads(row["policy"] or "{}")
    return bool(policy.get("manual") or policy.get("hold") or policy.get("layer") == "L0"
                or IDENTITY.search(row["title"] + "\n" + row["body"]))


_REVIEW_KINDS = {
    "fact": "事实", "decision": "决定", "preference": "偏好", "experience": "经验",
    "event": "事件", "entity": "实体", "related": "相关", "duplicate": "重复", "conflict": "分歧",
}


def reviewable(db, who, notes):
    """Recheck the owners' guards without turning a finding into a source."""
    import memory_events
    import project_evidence

    topics, branches = set(), set()
    for note in notes:
        uid, revision = note["id"], note["revision"]
        if auto_locked(db, who, uid, revision):
            return False
        if db.execute("""
            SELECT 1 FROM atlas_entries e JOIN json_each(e.path) path
            JOIN atlas_labels l ON l.project=e.project AND l.owner=e.owner AND l.locked=1
             AND l.node=json_extract(path.value,'$[0]')
            WHERE e.project=? AND e.owner=? AND e.note=? AND e.revision=? LIMIT 1""",
            (*who, uid, revision)).fetchone():
            return False
        event = note["event"]
        if event["source"] in ("writer", "learning") and not memory_events.source_live(db, who, event):
            return False
        record = note.get("record") or {}
        stated = project_evidence.branch_of(dict(title=note["title"],
            body=note["body"] + "\n" + record.get("evidence", "")))
        if stated is None or stated and record and stated != record["branch"]:
            return False
        branches.add(record.get("branch", stated))
        if note["topic"]:
            topics.add(note["topic"])
    return len(topics) <= 1 and len(branches) <= 1


def _reviewed_effect(task, notes, spans):
    """Bounded revision locators only. Disjoint excerpts do not prove causality."""
    findings = json.loads(task["findings"])
    if not isinstance(findings, list) or not 1 <= len(findings) <= 8:
        return None
    refs, kinds = [], []
    for finding in findings:
        if not isinstance(finding, dict) or finding.get("kind") not in _REVIEW_KINDS:
            return None
        kind = finding["kind"]
        if kind not in kinds:
            kinds.append(kind)
        anchors = finding.get("anchors")
        if not isinstance(anchors, list) or not 1 <= len(anchors) <= 4:
            return None
        for anchor in anchors:
            if not isinstance(anchor, list) or len(anchor) != 3 or any(type(i) is not int for i in anchor):
                return None
            i, start, stop = anchor
            if not 0 <= i < len(notes):
                return None
            note, (a, b) = notes[i], spans[i]
            if not (0 <= a <= start < stop <= b <= len(note["body"])) or stop - start > 120:
                return None
            event = note["event"]
            ref = dict(id=note["id"], revision=note["revision"], event=event["id"],
                       source=event["source"], source_event=event["source_event"], occurred=event["occurred"],
                       start=start, stop=stop, kind=kind)
            if ref not in refs:
                refs.append(ref)
    # An accepted relation is a private review aid; it never certifies either
    # fact. A partial citation is a classification only if the label permits it.
    pair = len({r["id"] for r in refs}) == 2
    if not pair and any(k in ("duplicate", "related", "conflict") for k in kinds):
        return None
    if pair:
        # A model may classify each side of a disagreement as a fact. Its
        # categories describe excerpts, never the truth of their relationship.
        relation = task["route"] if task["route"] in ("duplicate", "conflict") else "related"
        label = "已采纳关联线索 · " + _REVIEW_KINDS[relation]
    else:
        label = "已采纳分类 · " + "、".join(_REVIEW_KINDS[k] for k in kinds)
    return dict(job=task["job"], provider=task["provider"], updated=task["updated"], categories=kinds,
                label=label, refs=refs, effect="relation" if pair else "classification")


def reviewed(db, actor, queue=None, *, jobs=None):
    """Materialize current private review effects, never persisted edges or facts."""
    import project_evidence

    if (actor.get("access") != "studio" or not actor.get("id") or not project_evidence.authorized(db, actor)
            or not project_evidence.has_table(db, "managed_tasks")):
        return {}
    import agent_tools
    import automation_policy
    import managed_learning
    from file_guard import local_scan

    who = _identity(actor)
    generation = automation_policy.generation(db, who)
    if not managed_learning._active(db, who, generation):
        return {}
    sql = """SELECT * FROM managed_tasks
             WHERE project=? AND owner=? AND generation=? AND (
             (state='accepted' AND reason IN ('owner_review','astra_review')) OR
             (state='pending' AND provider='astra' AND trigger='daily' AND reason='review'
              AND route IN (SELECT value FROM json_each(?))))"""
    args = (*who, generation, json.dumps(list(managed_learning.AUTO_LINKS)))
    if jobs is not None:
        chosen = [jobs] if isinstance(jobs, str) else list(jobs)
        if not chosen:
            return {}
        sql += " AND job IN (SELECT value FROM json_each(?))"
        args += (json.dumps(chosen),)
    out = {}
    weights = None
    verified = {} if db.in_transaction else None
    with local_scan():
        for task in db.execute(sql + " ORDER BY updated DESC,rowid DESC", args):
            if task["provider"] != "local" and (queue is None or task["provider"] not in ("flash", "astra")):
                continue
            if weights is None:
                weights = hints(db, actor)
            try:
                # _inputs only checks the local policy and the preview digest.
                # No completion, model dispatch, or billable request is made.
                notes, spans, _ = managed_learning._inputs(db, who, queue, task, hints=weights, verified=verified)
                if not 1 <= len(notes) <= 2 or not reviewable(db, who, notes):
                    continue
                effect = (managed_learning.automatic_effect(db, who, task, notes, spans)
                          if task["state"] == "pending" else _reviewed_effect(task, notes, spans))
            except (agent_tools.Obsolete, PermissionError, KeyError, TypeError, ValueError):
                continue
            if effect:
                out[task["job"]] = effect
    return out


def _attach_reviews(view, effects):
    """Overlay only after syncing the original graph. No effect on traversal."""
    view["reviewed"] = []
    items = {(r["id"], r["revision"]): r for r in view["items"]}
    for effect in effects.values():
        keys = list(dict.fromkeys((r["id"], r["revision"]) for r in effect["refs"]))
        if any(key not in items for key in keys):
            continue
        view["reviewed"].append(effect)
        if effect["effect"] == "classification":
            items[keys[0]].setdefault("classifications", []).append(effect)
            continue
        a, b = (items[key] for key in keys)
        edge = _edge(a, b, "reviewed_relation", "automatic" if effect.get("automatic") else "accepted", effect["label"])
        edge.update(id=hashlib.sha256(("review:" + effect["job"]).encode()).hexdigest()[:32],
                    direction="undirected", trust="unverified", job=effect["job"], provider=effect["provider"],
                    refs=effect["refs"], discovered=effect["updated"])
        if effect.get("automatic"):
            edge["relation"] = effect["relation"]
        view["edges"].append(edge)
