"""Private, local topic directories. The caller owns authentication and the transaction."""

from collections import Counter, defaultdict
from datetime import date
import json
import re
import time
import unicodedata

import agent_tools
from memory import digest, new_id
from sharing import RESTRICTED

SCHEMA = """
CREATE TABLE IF NOT EXISTS atlas_entries(
    project TEXT NOT NULL, owner TEXT NOT NULL, note TEXT NOT NULL,
    revision INTEGER NOT NULL, signature TEXT NOT NULL, path TEXT NOT NULL, boundary TEXT NOT NULL,
    PRIMARY KEY(project,owner,note)
);
CREATE TABLE IF NOT EXISTS atlas_labels(
    project TEXT NOT NULL, owner TEXT NOT NULL, node TEXT NOT NULL,
    name TEXT, locked INTEGER NOT NULL, PRIMARY KEY(project,owner,node)
);
CREATE TABLE IF NOT EXISTS atlas_state(
    project TEXT NOT NULL, owner TEXT NOT NULL, version TEXT NOT NULL,
    sources TEXT NOT NULL, inverse TEXT, PRIMARY KEY(project,owner)
);
CREATE TRIGGER IF NOT EXISTS atlas_forget AFTER DELETE ON members
BEGIN
    DELETE FROM atlas_entries WHERE project=OLD.project AND owner=OLD.user;
    DELETE FROM atlas_labels WHERE project=OLD.project AND owner=OLD.user;
    DELETE FROM atlas_state WHERE project=OLD.project AND owner=OLD.user;
END;
"""

FIELDS = {
    "atlas.tree": (), "atlas.preview": (), "atlas.apply": ("fingerprint",),
    "atlas.rename": ("id", "name"), "atlas.lock": ("id", "locked"),
    "atlas.undo": ("batch",),
}
PRIVATE = re.compile(
    r"(?i)@|[<>\\]|(?:^|\s)/|/[\w.-]+/|\d(?:[ -]?\d){6,}|"
    r"姓名|联系人|电话|邮箱|住址|地址[:：]|收件人|账户|账号|工号|身份证|患者|病历|"
    r"微信号|车牌|出生日期|隐私|保密|家庭成员|先生|女士|[a-z0-9_-]{24,}"
)
# Domain vocabulary supplies word boundaries for continuous Chinese titles.
# No note kind participates in grouping. Unknown repeated spans can cluster
# without exposing arbitrary names or identifiers as directory labels.
TERMS = re.compile(
    r"客户服务|售后服务|知识库|数据分析|数据库|数据迁移|版本控制|自动化|供应链|"
    r"排班|客服|售后|退款|退货|物流|订单|发货|仓储|库存|销量|销售|营销|门店|"
    r"看板|报表|考核|绩效|培训|新人|课程|质检|话术|工单|反馈|投诉|采购|财务|预算|"
    r"旅行|行程|摄影|照片|阅读|学习|笔记|写作|翻译|设计|动画|图表|图标|布局|交互|"
    r"网络|路由|域名|证书|服务器|代理|容器|接口|索引|检索|搜索|缓存|向量|"
    r"备份|恢复|迁移|存储|归档|导出|导入|同步|冲突|故障|延迟|性能|兼容性|"
    r"安全|权限|登录|授权|审核|验收|评估|策略|模型|推理|部署|构建|编译|"
    r"发布|回滚|监控|调度|提醒|日程|电池|续航|耳机|手表|显示器|相机|音频|视频|降噪|音质|表带|充电|考勤|鉴权|服务端|客户端"
)
GENERIC = set("关于 如何 解决 问题 修复 记录 更新 测试 项目 方案 优化 调整 修改 一个 完成 新增 确认 处理 需要".split())
# Cross-cutting operations are usually better leaves than project roots.
ACTIONS = set("恢复 冲突 故障 验收 发布 回滚 评估 审核 导出 导入 备份 同步 部署".split())
PROCESS = re.compile(r"因为|由于|导致|原因|因此|于是|所以|随后|首先|然后|最后|结果|改为|改用|复测|回退|回滚|失败|验证|恢复|步骤|→")


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _unsafe(text):
    return any(_classify(text, "", {}))


# Only location syntax can take the label-only path. Keep all names, query
# values and path components visible to the sensitive-content checks.
NETWORK = re.compile(
    r"(?i)(?:地址:\s*)?(?:(?:https?|sftp|ftp|ssh|smb)://|(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"
    r"|(?:[a-f0-9]{0,4}:){3,7}[a-f0-9]{0,4}|::[a-f0-9]{1,4}|[a-f0-9]{1,4}::"
    r"|(?<![a-z0-9_-])(?:localhost|[a-z0-9.-]+\.local)(?![a-z0-9_-])|\bwww\.)"
)
PATH = re.compile(
    r"(?i)file://|[a-z]:\\|\\\\|~/|/(?:users|home|volumes|var|opt|tmp|etc|usr|mnt|srv)/"
    r"|(?:^|[\s:])/[\w.-]+|/[\w.-]+/"
)
CREDENTIAL = re.compile(
    r"(?i)\b(?:bearer|password|passwd|api[_ -]?key|access[_ -]?token|secret|credential)\b"
    r"|[?&](?:token|key|auth|sig|signature|session|code|ticket|jwt)=|凭据|口令|密钥|令牌|验证码"
)


_CALENDAR = re.compile(r"(?<![a-zA-Z0-9_-])(?<!\d )(?:19|20)\d{2}-\d{2}-\d{2}(?![0-9_-]| (?![0-2]\d:[0-5]\d)\d)")


def _calendar(match):
    try:
        date.fromisoformat(match[0])
    except ValueError:
        return match[0]
    return "〈日期〉"


def _classify(title, body, record):
    text = "\n".join((title, body, *record.values()))
    clean = unicodedata.normalize("NFKC", text)
    if RESTRICTED.search(clean):
        return "restricted", None
    if agent_tools.protected(text) or CREDENTIAL.search(clean):
        return "sensitive", None
    # Only the broad numeric heuristic needs a calendar exception. Credentials,
    # known-value checks and explicit restrictions above always see the original.
    checked = _CALENDAR.sub(_calendar, clean)
    network = NETWORK.search(clean)
    path = PATH.search(clean)
    if not network and not path:
        if agent_tools.PERSONAL.search(clean) or PRIVATE.search(checked):
            return "sensitive", None
        return None, None

    # Remove only known location markers. Do not discard an entire URL/path:
    # a phone number, credential or no-sharing instruction can be inside one.
    if re.search(r"\d(?:[ -]?\d){6,}|[a-z0-9_-]{24,}", checked, re.I):
        return "sensitive", None
    residual = NETWORK.sub(" ", clean)
    residual = re.sub(r"(?i)file://|[a-z]:\\", " ", residual)
    residual = residual.replace("/", " ").replace("\\", " ")
    if agent_tools.PERSONAL.search(residual) or PRIVATE.search(_CALENDAR.sub(_calendar, residual)):
        return "sensitive", None
    safe_title = unicodedata.normalize("NFKC", title)
    # Only take dictionary terms before a locator, never words inside it.
    prefix = PATH.split(NETWORK.split(safe_title, 1)[0], 1)[0]
    words = list(dict.fromkeys(TERMS.findall(prefix)))
    if not words and not network and re.search(r"(?i)/(?:users|home)/|\\users\\", clean):
        return "unclassified_path", None
    return None, " · ".join(words[:2]) or ("网络" if network else "存储")


def _identity(db, actor):
    if actor.get("access") != "studio" or not actor.get("private"):
        raise PermissionError("目录仅供本人在私人管理界面使用")
    who = actor["project"], actor["user"]
    if not db.execute("SELECT 1 FROM members WHERE project=? AND user=?", who).fetchone():
        raise PermissionError("空间成员授权已失效")
    if actor.get("id") and not db.execute(
        """SELECT 1 FROM clients WHERE project=? AND user=? AND id=? AND access='studio'
           AND private=1 AND (expires=0 OR expires>?)""", (*who, actor["id"], time.time())
    ).fetchone():
        raise PermissionError("管理会话已失效")
    return who


def _sources(db, who):
    private = db.execute("SELECT 1 FROM sqlite_master WHERE name='agent_private'").fetchone()
    sql = """SELECT n.id,n.revision,n.title,n.body,r.payload FROM notes n
             LEFT JOIN project_records r ON r.note=n.id AND r.revision=n.revision
             WHERE n.project=? AND n.owner=? AND n.scope='private' AND n.status='active'"""
    excluded = dict(local_only=0, restricted=0, sensitive=0, unclassified_path=0)
    if private:
        guard = """EXISTS (SELECT 1 FROM agent_private p
                   WHERE p.note=n.id AND p.owner=n.owner AND p.project=n.project)"""
        excluded["local_only"] = db.execute(
            """SELECT count(*) FROM notes n WHERE n.project=? AND n.owner=?
               AND n.scope='private' AND n.status='active' AND """ + guard, who
        ).fetchone()[0]
        sql += " AND NOT " + guard
    sources = {}
    for uid, rev, title, body, payload in db.execute(sql + " ORDER BY n.updated DESC,n.id DESC", who):
        record = json.loads(payload) if payload else {}
        reason, label = _classify(title, body, record)
        if reason:
            excluded[reason] += 1
            continue
        signature = digest(_json([uid, rev, title, body, record]))
        if label:
            # Domain-separate old assignments, including locks and cached previews.
            signature = digest(_json(["label-only", signature, label]))
            title, body, record = label, None, {}
        sources[uid] = (rev, signature, title, body, record)
    return sources, excluded


def _candidates(title):
    clean = unicodedata.normalize("NFKC", title).casefold()
    known = list(dict.fromkeys(TERMS.findall(clean)))
    spans = {}
    for match in re.finditer(r"[a-z][a-z0-9.+-]{1,23}|[\u3400-\u9fff]+", clean):
        token = match.group()
        if token.isascii():
            spans.setdefault(token, match.start())
            continue
        for i in range(len(token) - 1):
            for size in range(2, min(9, len(token) - i) + 1):
                word = token[i:i + size]
                if word not in GENERIC and not any(w in word for w in ("的", "了", "与", "和")):
                    spans.setdefault(word, match.start() + i)
    return known, spans


def _topics(titles):
    """Choose recurring phrases by document frequency within one dossier boundary."""
    candidates = {uid: _candidates(title) for uid, title in titles.items()}
    freq = Counter(word for known, spans in candidates.values() for word in spans)
    for uid, (known, spans) in candidates.items():
        shared = [w for w in spans if freq[w] > 1 and (w in known or not TERMS.search(w))]
        # A generic operation such as “恢复” must not merge unrelated subjects.
        concrete = [w for w in known if w not in ACTIONS]
        subjects = [w for w in shared if w not in ACTIONS and
                    (w in known or spans[w] == 0 or not concrete)]
        if not subjects:
            subjects = concrete or shared or known
        key = min(subjects, default="", key=lambda w: (
            -freq[w], w not in known, spans.get(w, len(titles[uid])), -len(w), w
        ))
        secondary = next((word for word in known if word != key), None)
        yield uid, key, secondary


def _node(who, parent, key):
    return digest(_json([*who, parent, key]))[:32]


def _paths(who, sources):
    groups = defaultdict(dict)
    for uid, (_, _, title, _, record) in sources.items():
        groups[(record.get("topic"), record.get("branch"))][uid] = title
    for (topic, branch), titles in groups.items():
        for uid, key, secondary in _topics(titles):
            path = []

            def add(token, label):
                parent = path[-1][0] if path else ""
                path.append([_node(who, parent, token), label])

            if topic:
                add("project:" + topic, topic)
                if branch:
                    add("branch:" + branch, branch)
            if key and key != topic:
                if TERMS.fullmatch(key):
                    add("theme:" + key, key)
                else:
                    # A person, device or customer name may recur too.
                    alias = _node(who, "", "phrase:" + key)[:6]
                    add("phrase:" + key, "专题 " + alias)
            if not path:
                add("unclassified", "待归类")
            if secondary and secondary != topic:
                add("detail:" + secondary, secondary)
            elif len(path) == 1:
                add("overview", "综合记录")
            yield uid, path


def _excerpt(title, body):
    """Extract complete clauses with negations intact. Never synthesize a conclusion."""
    summary = title if len(title) <= 48 else title[:47] + "…"
    if summary == body:
        summary = "查看原始记录"
    process = bool(PROCESS.search(body))
    parts = [p.strip() for p in re.split(r"[。！？；\n]+|(?<=\.)\s+", body) if p.strip()]
    if len(parts) == 1 and process:
        # Keep dependencies within each step and split only at explicit transitions.
        parts = re.split(r"[，,](?=因此|所以|随后|于是|然后|最后|改用|复测|结果)", parts[0])
    limit = 5 if process else 3
    selected = list(range(len(parts)))
    if len(parts) > limit:
        marked = [i for i in selected[1:-1] if PROCESS.search(parts[i])]
        interior = list(dict.fromkeys(marked + selected[1:-1]))
        selected = sorted([0, *interior[:limit-2], len(parts)-1])
    atoms = []
    for i in selected:
        part = parts[i]
        if len(part) > 76:
            part = part[:48] + "…" + part[-24:]
        elif part == body:
            if len(part) < 24:
                continue
            part = part[:len(part)//2] + "…"
        if part != summary:
            atoms.append(part)
    if not process and len(atoms) > 1 and len(atoms[0]) <= 40:
        summary += " · " + atoms.pop(0)
    return summary, atoms, process


def _read(db, who):
    entries = {
        uid: [rev, sig, json.loads(path), group] for uid, rev, sig, path, group in db.execute(
            "SELECT note,revision,signature,path,boundary FROM atlas_entries WHERE project=? AND owner=?", who)
    }
    labels = {
        node: [name, bool(locked)] for node, name, locked in db.execute(
            "SELECT node,name,locked FROM atlas_labels WHERE project=? AND owner=?", who)
    }
    state = db.execute("SELECT version,sources,inverse FROM atlas_state WHERE project=? AND owner=?", who).fetchone()
    version, source_hash, inverse = state or ("", "", None)
    return entries, labels, version, source_hash, inverse


def _plan(who, sources, entries, labels):
    result = {}
    for uid, path in _paths(who, sources):
        old = entries.get(uid)
        # A lock controls regrouping, never an explicit change of dossier or branch.
        boundary = ("label-only" if sources[uid][3] is None
                    else digest(_json(agent_tools.group(sources[uid][4]))))
        if old and old[3] == boundary and any(
            labels.get(node, (None, False))[1] for node, _ in old[2]
        ):
            path = old[2]
        result[uid] = [*sources[uid][:2], path, boundary]
    return result


def _tree(sources, entries, labels, batch):
    nodes, items = {}, []
    for uid, (rev, signature, title, body, record) in sources.items():
        row = entries.get(uid)
        if not row or row[:2] != [rev, signature]:
            continue
        parent = ""
        for node, default in row[2]:
            name, locked = labels.get(node, (None, False))
            if node not in nodes:
                label = name or default
                if _unsafe(label):
                    label = "已隐藏"
                nodes[node] = dict(id=node, parent=parent, name=label, locked=locked, count=0)
            nodes[node]["count"] += 1
            parent = node
        if body is None:
            summary, atoms, process = title + "（已隐藏详情）", [], False
        else:
            summary, atoms, process = _excerpt(title, body)
        items.append(dict(id=uid, revision=rev, node=parent, summary=summary, atoms=atoms,
                          redacted=body is None, process=process, stage=record.get("stage", "unknown"),
                          certainty=record.get("certainty", "reported")))
    return dict(nodes=list(nodes.values()), items=items, batch=batch)


def _inverse(before, after):
    return {key: before.get(key) for key in before.keys() | after.keys()
            if before.get(key) != after.get(key)}


def _patch(current, changes):
    result = current.copy()
    for key, value in changes.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = value
    return result


def _save(db, who, old, new, source_hash, undo=False, token=None):
    entries, labels = new
    changes = [_inverse(a, b) for a, b in zip(old, new)]
    if not any(changes) and not undo:
        return None
    for uid in changes[0]:
        if uid not in entries:
            db.execute("DELETE FROM atlas_entries WHERE project=? AND owner=? AND note=?", (*who, uid))
        else:
            rev, signature, path, boundary = entries[uid]
            db.execute("INSERT OR REPLACE INTO atlas_entries VALUES(?,?,?,?,?,?,?)",
                       (*who, uid, rev, signature, _json(path), boundary))
    for node in changes[1]:
        if node not in labels:
            db.execute("DELETE FROM atlas_labels WHERE project=? AND owner=? AND node=?", (*who, node))
        else:
            db.execute("INSERT OR REPLACE INTO atlas_labels VALUES(?,?,?,?,?)", (*who, node, *labels[node]))
    version = new_id()
    db.execute("INSERT OR REPLACE INTO atlas_state VALUES(?,?,?,?,?)",
               (*who, version, source_hash, None if undo else _json([token, changes])))
    return version


def _run(db, actor, cmd, automatic=False):
    who = _identity(db, actor)
    sources, excluded = _sources(db, who)
    result = _operate(db, who, sources, cmd, automatic)
    result.update(excluded=sum(excluded.values()), excluded_by_reason=excluded)
    return result


def _operate(db, who, sources, cmd, automatic):
    entries, labels, version, previous, inverse = _read(db, who)
    batch = version if inverse else None
    token = None
    current = (entries, labels)
    source_hash = digest(_json({uid: row[1] for uid, row in sources.items()}))
    if previous != source_hash:
        batch = None
    op = cmd["op"]
    # A manual lock change requires regrouping. Undo, in contrast, must not
    # be immediately reapplied by the next scheduled pass on the same input.
    last_token, changes = json.loads(inverse) if inverse else (None, None)
    unchanged = previous == source_hash and (not inverse or last_token is not None)
    if op == "atlas.tree" or (automatic and unchanged):
        return _tree(sources, entries, labels, batch)
    if op in ("atlas.preview", "atlas.apply"):
        planned = _plan(who, sources, entries, labels)
        fp = digest(_json([who, version, source_hash, planned, labels]))
        if op == "atlas.preview":
            return dict(_tree(sources, planned, labels, batch), fingerprint=fp)
        if not automatic and cmd["fingerprint"] != fp:
            if previous == source_hash and cmd["fingerprint"] == last_token:
                return _tree(sources, entries, labels, batch)
            raise ValueError("来源或目录已变化，请重新预演")
        token = fp
        entries = planned
    elif op == "atlas.undo":
        if not batch or batch != cmd["batch"] or source_hash != previous:
            raise ValueError("批次无效或来源已变化")
        entries, labels = (_patch(rows, diff) for rows, diff in zip(current, changes))
        if cmd.get("preview", False):
            return _tree(sources, entries, labels, None)
    else:
        node = cmd["id"]
        visible = _tree(sources, entries, labels, batch)["nodes"]
        if not any(item["id"] == node for item in visible):
            raise ValueError("目录已失效")
        labels = labels.copy()
        name, locked = labels.get(node, (None, False))
        if op == "atlas.rename":
            name = cmd["name"]
            if (not isinstance(name, str) or not 1 <= len(name) <= 80 or name != name.strip()
                    or re.search(r"[\x00-\x1f\x7f]", name) or _unsafe(name)):
                raise ValueError("请使用安全的短目录名")
        else:
            locked = cmd["locked"]
            if type(locked) is not bool:
                raise ValueError("锁定状态无效")
        if name is None and not locked:
            labels.pop(node, None)
        else:
            labels[node] = [name, locked]
    saved = _save(db, who, current, (entries, labels), source_hash, op == "atlas.undo", token)
    return _tree(sources, entries, labels, None if op == "atlas.undo" else saved or batch)


def handle(db, actor, payload):
    if type(payload) is not dict or not isinstance(payload.get("op"), str):
        raise ValueError("目录操作无效")
    op = payload["op"]
    if op not in FIELDS:
        raise ValueError("未知目录操作")
    keys = {"op", *FIELDS[op]}
    if op == "atlas.undo" and "preview" in payload:
        if type(payload["preview"]) is not bool:
            raise ValueError("预演参数无效")
        keys.add("preview")
    if set(payload) != keys:
        raise ValueError("目录参数无效")
    for field, size in (("id", 32), ("fingerprint", 64), ("batch", 32)):
        if field in payload and (not isinstance(payload[field], str)
                                 or not re.fullmatch(f"[0-9a-f]{{{size}}}", payload[field])):
            raise ValueError("目录标识无效")
    return _run(db, actor, payload)


def refresh(db, actor):
    return _run(db, actor, {"op": "atlas.apply"}, automatic=True)
