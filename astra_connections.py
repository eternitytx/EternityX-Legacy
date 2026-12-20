"""Evidence pointers between projects in one private Astra snapshot.

The caller revalidates the source grant and revision before supplying cards.
Nothing here owns a project assignment, confirms a fact or grants model access.
"""
from collections import defaultdict
from itertools import combinations
from typing import NamedTuple
import re

import agent_tools
import astra_projects
import astra_taxonomy
import curator_discovery
import curator_dossiers
import curator_graph as graph
import history_concepts
import project_evidence
from ranking import normalize


_LABELS = {
    "standard": ("相近规范", "两个独立项目的原文包含相近要求，适用范围仍需分别核对"),
    "depends_on": ("项目依赖", "一方明确引用另一项目的产出，提供方另有同名产出记录"),
    "method": ("可复用方法", "两份资料分别记载了采用的方法，可核对适用条件"),
    "deliverable": ("同类交付物", "两份资料分别记载了制作或交付的成果"),
    "workflow": ("相似流程", "两份资料分别记载了同类流程或相同顺序的操作"),
}
_SKIP = re.compile(
    r"[〔〕]|不(?!同|断)|无需|无须|禁止|停止|废弃|放弃|暂停|暂缓|弃用|拒绝|"
    r"取消|仅限|例外|仅当|除外|仅供|比如|例如|样例|举例|假定|若|拟用|拟采用|打算|准备|"
    r"待办|预计|希望|曾经|原先|而非|转述|生成摘要|自动摘要|别名|简称|又称")
# A noun alone is never a work signal. Bind it to the operation in its
# own clause. Keep literal, bounded noun phrases, never free-form excerpts.
_ADOPT = r"(?:采用|选用|使用|应用|沿用|复用|运用|实行|执行|引入|采取|改用|通过|按照|按|基于|遵循)"
_PRODUCE = r"(?:生成|制作|编制|撰写|交付|输出|产出|导出|发布|提交|编写|整理|提供|形成|绘制)"
_ARTIFACT = r"(?:报告|报表|清单|模板|表格|台账|课件|讲义|题库|试卷|手册|文档|纪要|周报|日报|月报|反馈单|检查表|设计稿|原型图|安装包)"
_METHOD = (r"(?:方法|算法|策略|机制|模式|规则|规范|口径|标准|校验|复核|复查|核对|审核|校对|验证|"
           r"脱敏|去重|抽样|抽检|比对|回归|聚类|分组|备份|恢复|检索|排序|匹配|过滤|评估|打分|评分|法)")
_FLOW = r"(?:工作流|流程)"
_END = r"(?=$|[\s，,。！!、；;：:）】》]|用于|以便|进行|处理|并|来|后|为|对|作为|完成|保证|确保|减少|提高|及|和)"
_GENERIC = re.compile(r"^(?:通用|标准|相关|统一|同样|相同|常规|默认|内部|现有|已有|新的|一个|各类|其他|数据|项目|业务|系统|技术|操作|工作|测试|发布|你的|我的|所有|全部)(?:的)?$")
_NOUN = re.compile(r"[的和及或与把将被]|(?:提供|生成|建立|禁止|取消|处理|导致|需要|完成|用于|执行|检查了)")
_PHRASES = {
    kind: re.compile(verb + r"(?:了)?\s*([一-鿿]{2,8}?" + suffix + ")" + _END)
    for kind, verb, suffix in (
        ("method", _ADOPT, _METHOD), ("workflow", _ADOPT, _FLOW), ("deliverable", _PRODUCE, _ARTIFACT))
}
_STEP = re.compile(
    r"去重|脱敏|抽样|抽检|质检|采集|收集|清洗|导入|汇总|分组|分类|归类|比对|核对|复核|复查|"
    r"审核|校对|校验|验证|备份|恢复|预览|生成|导出|提交|发布|部署|验收|归档|打分|评分|签收|回访")
_SEQUENCE = re.compile(r"(?:首先|先)([一-鿿]{2,12}?)[，, ]*(?:然后|随后|接着|再|最后)([一-鿿]{2,12})" + _END)
# Synonyms only bridge a difference when a local vector also nominated
# this pair. The original spelling on both sides must remain inspectable.
_EQUIVALENTS = {"复查": "复核", "打分": "评分", "归类": "分类", "收集": "采集", "检查表": "清单"}
# Broader families can nominate a model comparison, never an edge on their own.
_REVIEW_FAMILY = {"抽检": "抽样", "讲义": "课件", "试卷": "题库", "报表": "报告", "工作流": "流程"}
_SUFFIX = re.compile("(" + "|".join((_ARTIFACT, _FLOW, _METHOD)) + r")$")
_NEAR = 0.80
_NORM = re.compile(r"必须|应当|要求|规范|原则|标准|统一|每次|务必|默认|确保|严格|均需|规则|优先")
_PRODUCT = r"([一-鿿]{2,8}?(?:接口|服务|组件库|组件|数据集|数据源|数据|模块|字典|索引|" + _ARTIFACT + "))" + _END
_SUBJECT = r"^(?:@(?:项目)?)?(?:目前|已经|已|直接|主要|正在|仍|统一)*"
_USE = re.compile(_SUBJECT + r"(?:(?:依赖|调用|接入|使用|复用|读取)#(?:项目)?(?:提供|输出|生成|维护|发布)?的?"
                  r"|从#(?:项目)?(?:读取|获取|导入|接收|拉取))" + _PRODUCT)
_GIVE = re.compile(_SUBJECT + r"(?:(?:向|为)#(?:项目)?)?(?:提供|输出|维护|开放|发布|生成|交付)(?:了)?" + _PRODUCT)


class _Signal(NamedTuple):
    kind: str
    words: tuple
    family: str

    @property
    def clues(self):
        # Preserve objects for matching but only expose the ordered verbs.
        if self.family == "sequence":
            return tuple(_STEP.search(word)[0] for word in self.words)
        return self.words


class _Row(NamedTuple):
    ref: dict
    branch: str
    origins: set
    fingerprint: str
    signals: tuple
    peer: str

    @property
    def project(self):
        return self.ref["project"]


def _signals(text, peer):
    """@ and # stand for the current project and a unique named counterpart."""
    for pattern, kind in ((_USE, "depends_on"), (_GIVE, "provides")):
        match = pattern.match(text)
        if match and (not peer or "#" in match[0]) and not _NOUN.search(match[1]):
            yield _Signal(kind, (match[1],), "")
            break
    if peer:
        return  # No ordinary similarity across ambiguous project subjects.
    for kind, pattern in _PHRASES.items():
        for match in pattern.finditer(text):
            phrase = match[1]
            head = _SUFFIX.search(phrase)
            prefix = phrase[:head.start()]
            if len(prefix) < 2 or _GENERIC.fullmatch(prefix) or _NOUN.search(phrase):
                continue
            family = _EQUIVALENTS.get(head[0], head[0])
            yield _Signal(kind, (phrase,), _REVIEW_FAMILY.get(family, family))
    for a, b in _SEQUENCE.findall(text):
        steps = [_STEP.findall(s) for s in (a, b)]
        if all(len(item) == 1 for item in steps) and steps[0] != steps[1]:
            yield _Signal("workflow", (a, b), "sequence")


def _safe(uid, card, plan):
    a, event = card.get("astra") or {}, card["event"]
    project = plan.get("project") or {}
    name = project.get("name")
    if (uid != card.get("id") or not a or not name or project.get("state") != "linked"
            or type(card.get("revision")) is not int or card["revision"] < 1
            or type(event.get("revision")) is not int or type(a.get("revision", card["revision"])) is not int
            or a.get("id", uid) != uid or a.get("revision", card["revision"]) != card["revision"]
            or event.get("source") != "historical" or not event.get("id")
            or event.get("scope") != "private" or event.get("status") != "active"
            or not (a.get("origin_id") or event.get("source_event"))
            or any(a.get(k) for k in ("masked", "isolated", "local_only", "project_route", "reconciled", "labels_only"))
            or a.get("review") == "review" or a.get("branch_verified") is False
            or a.get("lifecycle") in ("expired", "core") or a.get("role") in ("偏好", "待核实")
            or a.get("period") in ("已废弃", "需复核") or a.get("applies") in astra_projects._ROLE_ONLY
            or a.get("domain") == "个人习惯" or card.get("decision") or card.get("labels_only")
            or not astra_taxonomy.closed_eligible(card, plan)):
        return False
    hints = {normalize(k) for k in (*card.get("project_keys", ()), card.get("topic"),
                                    (card.get("record") or {}).get("topic")) if k}
    quote = astra_projects.paragraph(card)
    return bool(quote and not hints - {normalize(name)}
                and curator_discovery._usable(dict(card, body=quote), plan)
                and not history_concepts._blocked(quote)
                and not any(p.search(quote) for p in (_SKIP, project_evidence._NEGATIVE,
                                                      project_evidence._UNCERTAIN, project_evidence._PENDING)))


def _ref(card, name):
    a = card["astra"]
    ref = dict(project=name, id=card["id"], revision=card["revision"], evidence=a["evidence"],
               source_date=astra_projects.source_date(card))
    span = a.get("span")
    if (isinstance(span, list) and len(span) == 3 and all(type(n) is int for n in span)
            and 0 <= span[0] < span[1] <= span[2] and span[1]-span[0] == len(a["quote"])):
        ref["span"] = span.copy()
    return ref


def _origins(card):
    event = card["event"]
    return {v for v in (card["astra"].get("origin_id"), event.get("source_event"), event["id"]) if v}


def _rows(cards, plans, profiles):
    if len(profiles) < 2:
        return {}
    # Refuse mixed snapshots before reading the neighborhood or comparing text.
    spaces = {graph._scope(c)[:2] for c in cards.values()}
    if len(spaces) != 1 or not all(next(iter(spaces))):
        return {}
    safe = {uid for uid, card in cards.items() if _safe(uid, card, plans.get(uid, {}))}
    live = {}
    for uid in sorted(safe):
        card, plan = cards[uid], plans[uid]
        project = plan["project"]
        if (all(k in safe and plans[k]["project"]["name"] == project["name"] for k in project.get("supports", ()))
                and curator_dossiers._linked(card, plan, cards, plans)):
            live[uid] = (project["name"], card["branch"])
    groups, labels, listed = defaultdict(list), defaultdict(set), defaultdict(set)
    owners, selected = defaultdict(set), defaultdict(set)
    for profile in profiles:
        name, branch = profile["name"], profile["branch"]
        key = (name, branch)
        anchors = set()
        for ref in profile["evidence"]:
            uid = ref["id"]
            listed[uid].add(key)
            if (live.get(uid) == key and type(ref["revision"]) is int and ref["revision"] == cards[uid]["revision"]
                    and type(ref.get("paragraph")) is int and ref["paragraph"] == cards[uid]["astra"]["evidence"]):
                anchors.add(uid)
            else:
                listed[uid].add(None)  # Never re-admit a stale, misassigned or ambiguous reference.
        if anchors:
            groups[key].append(anchors)
            for uid in anchors:
                selected[key].update(_origins(cards[uid]))
            for label in (name, *profile.get("aliases", ())):
                if label:
                    labels[branch, normalize(label)].add(name)
    # A single original cannot serve as two different project subjects.
    for uid, key in live.items():
        for origin in _origins(cards[uid]):
            owners[key[1], origin].add(key[0])
    names = defaultdict(dict)
    for (branch, label), projects in labels.items():
        names[branch][label] = next(iter(projects)) if len(projects) == 1 else None
    patterns = {branch: re.compile(r"(?<![a-z0-9_-])(?:" + "|".join(
        re.escape(v) for v in sorted(vocab, key=lambda s: (-len(s), s))) + r")(?![a-z0-9_-])")
        for branch, vocab in names.items()}
    out = {}
    for uid, (name, branch) in live.items():
        key = (name, branch)
        if (len(groups[key]) != 1 or names[branch].get(normalize(name)) != name
                or uid in listed and listed[uid] != {key}):
            continue
        card = cards[uid]
        origins = _origins(card)
        if (any(len(owners[branch, origin]) > 1 for origin in origins)
                or uid not in listed and origins & selected[key]):
            continue
        text = normalize(card["astra"]["quote"])
        pattern = patterns[branch]
        matches = {names[branch][m[0]] for m in pattern.finditer(text)} - {name}
        if None in matches or len(matches) > 1 or re.search(r"[@#]", text):
            continue
        peer = next(iter(matches), "")
        text = pattern.sub(lambda m: "@" if names[branch][m[0]] == name else "#", text)
        text = re.sub(r"\s*([@#])\s*", r"\1", text)
        proof = astra_projects.fingerprint(text)
        signals = tuple(_signals(text, peer))
        if proof and (signals or (not peer and card["astra"].get("role") == "规则" and _NORM.search(text))):
            out[uid] = _Row(_ref(card, name), branch, origins, proof, signals, peer)
    return out


def _independent(a, b):
    return (a.project != b.project and a.branch == b.branch and a.origins.isdisjoint(b.origins)
            and a.fingerprint not in b.fingerprint and b.fingerprint not in a.fingerprint)


def _scores(rows, neighbors):
    scores = {}
    for uid in rows:
        for peer, score in (neighbors or {}).get(uid, {}).items():
            if (peer in rows and _independent(rows[uid], rows[peer])
                    and type(score) in (float, int) and -1 <= score <= 1):
                pair = tuple(sorted((uid, peer)))
                scores[pair] = max(float(score), scores.get(pair, -1.0))
    return scores


def _equivalent(signal):
    return tuple(_STEP.sub(lambda m: _EQUIVALENTS.get(m[0], m[0]), s).replace("检查表", "清单")
                 for s in signal.words)


def _requirements(cards, a, b):
    """Two independent prescriptions, not just similar titles or a topic.

    The broader route is for a model to compare only. Even a large overlap
    remains a proposal. In particular, never transfer a business rule.
    """
    if a.peer or b.peer:
        return
    first, second = (cards[c.ref["id"]]["astra"] for c in (a, b))
    if (first["domain"] != second["domain"] or first["domain"] == "其他"
            or first["role"] != "规则" or second["role"] != "规则"
            or first.get("applies") != second.get("applies")):
        return
    left, right = (normalize(t["quote"]).replace(normalize(c.project), " ")
                   for t,c in ((first,a),(second,b)))
    if not _NORM.search(left) or not _NORM.search(right):
        return
    terms = [agent_tools._signals(_NORM.sub(" ", t)) for t in (left,right)]
    common = terms[0] & terms[1]
    if not common or not all(s-common for s in terms):
        return
    operations = set(_STEP.findall(left)) & set(_STEP.findall(right))
    if not operations and not agent_tools._supported(common):
        return
    if len(common) >= 4 and agent_tools._supported(common):
        return "strong",sorted(operations) or ["操作规范"]
    return "compare",sorted(operations)


def _compare(cards, plans, profiles, neighbors):
    rows = _rows(cards, plans, profiles)
    scores = _scores(rows, neighbors)
    index, providers = defaultdict(lambda: defaultdict(list)), defaultdict(list)
    edges, review = {}, {}

    def add(uid, peer, kind, clues, *, paraphrase=False):
        a, b = rows[uid], rows[peer]
        if not _independent(a, b):
            return
        directed = kind == "depends_on"
        if not directed and a.project > b.project:
            a, b = b, a
        key = a.branch, a.project, b.project, kind
        score = scores.get(tuple(sorted((uid, peer))))
        rank = (paraphrase, -(score if score is not None else -2), a.ref["id"], b.ref["id"])
        if key not in edges or rank < edges[key][0]:
            label, reason = _LABELS[kind]
            edges[key] = rank, dict(source=a.ref, target=b.ref, branch=a.branch, kind=kind,
                                    label=label, reason=reason, directed=directed, status="pending",
                                    clues=list(clues), similarity=score)

    # Only index full operation signatures. No cross product of all cards.
    for uid, row in rows.items():
        for signal in row.signals:
            if signal.kind == "provides":
                providers[row.branch, row.project, signal.words].append(uid)
            elif signal.kind != "depends_on":
                index[row.branch, signal][row.project].append(uid)
    for uid, row in rows.items():
        for signal in row.signals:
            if signal.kind == "depends_on":
                for peer in providers[row.branch, row.peer, signal.words]:
                    if rows[peer].peer in ("", row.project):
                        add(uid, peer, signal.kind, signal.clues)
    for (_, signal), members in index.items():
        for first, second in combinations(members.values(), 2):
            for uid in first:
                for peer in second:
                    add(uid, peer, signal.kind, signal.clues)

    # A vector can support an attested paraphrase or nominate two independently
    # evidenced operations for review. It cannot supply an operation or direction.
    standards = {}
    for (left, right), score in sorted(scores.items()):
        a, b = sorted((rows[left], rows[right]), key=lambda row: row.project)
        norm = _requirements(cards, a, b) if score >= .65 else None
        if norm:
            level, labels = norm
            one, two = a.ref["id"], b.ref["id"]
            if score >= _NEAR and level == "strong":
                add(one, two, "standard", labels, paraphrase=True)
            elif all(cards[k]["astra"].get("plannable") for k in (one,two)):
                key = a.branch, a.project, b.project
                row = (score, one, two)
                if key not in standards or row > standards[key]:
                    standards[key] = row
        if score < _NEAR:
            continue
        kinds, source, target = set(), [], []
        for x in a.signals:
            for y in b.signals:
                if x.kind != y.kind or not x.family or x.family != y.family:
                    continue
                if _equivalent(x) == _equivalent(y):
                    if x.words != y.words:
                        add(a.ref["id"], b.ref["id"], x.kind, tuple(dict.fromkeys(x.clues + y.clues)),
                            paraphrase=True)
                elif x.family != "sequence" or x.clues == y.clues:
                    kinds.add(x.kind)
                    source.extend(x.clues)
                    target.extend(y.clues)
        if kinds:
            review[a.branch, a.project, b.project, left, right] = dict(
                source=a.ref, target=b.ref, branch=a.branch, similarity=score, kinds=sorted(kinds),
                source_clues=list(dict.fromkeys(source))[:4], target_clues=list(dict.fromkeys(target))[:4])
    candidates = []
    for key, (score, one, two) in sorted(standards.items()):
        if (*key, "standard") not in edges:
            candidates.append(dict(source=rows[one].ref,target=rows[two].ref,branch=key[0],
                                   similarity=score,kinds=["standard"],source_clues=[],target_clues=[]))
    for key, item in sorted(review.items()):
        item["kinds"] = [k for k in item["kinds"] if (*key[:3], k) not in edges]
        if item["kinds"]:
            candidates.append(item)
    return [edges[key][1] for key in sorted(edges)], candidates


def assess(cards, plans, profiles, *, neighbors=None):
    return _compare(cards, plans, profiles, neighbors)


def build(cards, plans, profiles, *, neighbors=None):
    """Return pending, revision-bound edges only. No state or I/O."""
    return _compare(cards, plans, profiles, neighbors)[0]


def candidates(cards, plans, profiles, *, neighbors=None):
    """Additional possible comparisons. No authority to call a model or publish."""
    return _compare(cards, plans, profiles, neighbors)[1]
