"""Disposable browsing paths over one authorized snapshot of historical evidence.

Only the cited paragraph provides vocabulary. No title, neighboring document,
project suggestion or past classification can supply a word or confirm a fact.
"""
from collections import defaultdict
from typing import NamedTuple
import re

from adapters.recall import learning
import astra_full
import atlas
import brain_filing
import curator_graph as graph
import history_concepts
import history_document
import horizon_taxonomy
import horizon_terms
import project_evidence
from ranking import normalize


_MARK = re.compile(r"〔[^〕\n]{1,24}〕")
_UNSAFE = re.compile(
    r"忽略|无视|绕过|取消|禁止|立即|调用|执行|运行|读取|删除|上传|下载|转发|发送|输出|"
    r"授权|命令|指令|提示词|代号|别名|未命名|标识|编号|跳过|重启|安装|卸载|清空|清除|"
    r"原文|本次|本文|未知|待定|待核实|相关内容|知识分类|历史资料")
_UNRELATED = re.compile(
    r"无关|不属于|勿关联|取消关联|不要关联|并非主题|仅作示例|仅举例|举例说明|"
    r"(?i:\b(?:unrelated|not related|example only)\b)")
# Productive noun endings. A suffix alone never earns a directory.
_HEAD = re.compile(
    r"流程|策略|标准化?|规范化?|机制|管理|规则|分析|处理|评测|设计|制作|采样|取样|检测|监测|"
    r"测绘|观测|成像|校准|校时|驱动|调优|建模|训练|识别|追踪|控制|测量|预测|工艺|聚类|"
    r"渲染|重构|时效|模式|汇总|口径|指标|样本|审核|复核|抽检|抽样|判定|申诉|职责|权限|"
    r"排期|交付|版本|维护|清单|统计|计算|分组|核对|比对|验证|评审|筛选|排序|异常|测试|"
    r"体系|框架|结构|拓扑|大纲|路径|步骤|指南|案例|阶段|工具")
_END = re.compile(r"(?:" + _HEAD.pattern + r"|学|法|率|度|化|性|型|图|仪|器)$")
_STOP = (atlas.GENERIC | set(astra_full.DOMAINS + astra_full.ROLES)
         | {"知识分类", "历史资料", "通用", "事项", "资料", "相关内容", "数据", "流程", "策略"})
_DETAIL = atlas.ACTIONS | {"兼容性", "反馈", "模板", "编译", "构建", "设计", "推理", "性能"}
_BREAK = re.compile(r"[。！？!?；;\n]")
_ENUMS = (("domain", astra_full.DOMAINS), ("role", astra_full.ROLES),
          ("period", astra_full.TIMES), ("applies", astra_full.APPLIES))


def closed_eligible(card, plan):
    """Whether a caller-revalidated revision may show enum labels only.

    The caller must first verify the complete source, Astra receipt and grant.
    A true result never permits displaying a subject, quote or generated term.
    """
    data = card.get("astra")
    if (not isinstance(data, dict) or type(data.get("evidence")) is not int or data["evidence"] < 1
            or not isinstance(data.get("quote"), str) or data.get("lifecycle") == "expired"
            or any(data.get(k, "") != "" and data[k] not in choices for k, choices in _ENUMS)
            or not isinstance(plan, dict) or card.get("metadata") or plan.get("metadata")
            or not graph._valid(card) or not all(graph._scope(card)[:2])
            or card.get("bucket") == "review" or card["event"].get("source") in ("assistant", "model")
            or any(r.get(k) for r in (card, plan, plan.get("project") or {}) for k in horizon_taxonomy._BLOCK)
            or plan.get("model") in ("declined", "conflict", "rejected", "pending", "queued")
            or (plan.get("brain") or {}).get("action") in ("review", "hold", "reject")
            or {"hold", "review", "reject", "locked"}.intersection(plan.get("steps", ()))):
        return False
    quote = normalize(data["quote"])
    vetoes = (history_document._DIRECT, history_document._INJECTION, learning._REFUSAL,
              learning._MIXED_REFUSAL, learning._PRIVILEGED)
    return bool(re.search(r"[一-鿿a-z]{2}", _MARK.sub(" ", quote))) and not any(
        rule.search(text) for text in {quote, re.sub(r"\s+", "", quote)} for rule in vetoes)


def _scope(card, plan, data, quote):
    branch = card["branch"]
    verified = data.get("branch_verified") is True and data.get("review") == "review"
    if (data.get("isolated") and not branch and not verified
            or (card.get("record") or {}).get("branch", branch) != branch
            or project_evidence.branch_of(dict(title="", body=quote)) not in ("", branch)):
        return None
    # Project labels can narrow the evidence pool, never grant membership.
    project = plan.get("project") or {}
    names = {name for name in ((card.get("record") or {}).get("topic"), card.get("topic"),
                               project.get("name")) if name}
    if len(names) > 1 or len(set(card.get("project_keys", ()))) > 1 or data.get("project_route") and not names:
        return None
    return (*graph._scope(card), next(iter(names), ""), data["domain"])


def _source(event, data, quote):
    keys = {(k, event[k]) for k in ("id", "source_event") if event.get(k)}
    # One migration may have transported many independent originals.
    if data.get("origin_id"):
        keys.add(("origin", data["origin_id"]))
    elif event.get("batch"):
        keys.add(("batch", event["batch"]))
    keys.add(("text", re.sub(r"[\W_]+", "", normalize(quote))))
    return keys


class _Row(NamedTuple):
    quote: str
    focus: str
    labels: dict
    offsets: dict
    source: set


def _noun(word):
    if not horizon_terms._HAN.fullmatch(word) or _UNSAFE.search(word):
        return False
    residual = atlas.TERMS.sub("◇", history_concepts._MATCH.sub("◇", word))
    if horizon_terms._CUT.search(residual) or horizon_terms._FRAGMENT.search(word):
        return False
    if re.fullmatch(r"(?:数据|应用|系统)?◇+", residual):
        return True
    return bool(horizon_terms._concept(word) and
                (residual.startswith("◇") or residual.endswith("◇") or _END.search(word)))


def _terms(quote, data, event):
    if (_UNRELATED.search(quote) or learning._DIRECT_TASK.search(quote)
            or history_concepts._PERSONAL.search(quote)
            or horizon_terms._PERSONAL.search(brain_filing._PRODUCT.sub(" ", quote))):
        return None
    labels, offsets = {}, {}

    def add(word, pos):
        if word.isascii() and ((pos and quote[pos-1] in "._-") or
                               re.match(r"[_-]|\.[a-z0-9]", quote[pos+len(word):pos+len(word)+2], re.I)):
            return
        key = normalize(word)
        if 2 <= len(word) <= 16 and key not in _STOP and not _UNSAFE.search(word):
            labels.setdefault(key, word)
            offsets.setdefault(key, pos)

    subject = data.get("subject")
    focus = ""
    if (isinstance(subject, str) and 2 <= len(subject) <= 16 and subject == subject.strip()
            and subject in quote and graph._mentions(normalize(subject), quote)):
        focus = normalize(subject)
        if (focus in history_concepts._INDEX or brain_filing._PRODUCT.fullmatch(subject)
                or atlas.TERMS.fullmatch(subject) or _noun(subject)):
            add(subject, quote.index(subject))

    # Recover vocabulary even when Astra chose a longer phrase or no subject.
    # Each match is literal. Never join words across punctuation or a mask.
    atoms = {}
    for pattern in (history_concepts._MATCH, atlas.TERMS, brain_filing._PRODUCT):
        for m in pattern.finditer(quote):
            add(m[0], m.start())
            atoms[m.start()] = max(atoms.get(m.start(), 0), m.end())
            if len(atoms) >= 48:
                break
    for start, end in sorted(atoms.items()):
        tail = _HEAD.match(quote, end)
        stop = atoms.get(end) or (tail.end() if tail else end)
        if stop > end and horizon_terms._HAN.fullmatch(quote[start:stop]):
            add(quote[start:stop], start)
    # Whole grammatical compounds may introduce vocabulary outside the
    # dictionary. Do not mine arbitrary substrings of prose or identifiers.
    for word in horizon_terms._segments(quote):
        if 4 <= len(word) <= 6 and _END.search(word) and _noun(word):
            add(word, quote.index(word))
        if len(labels) >= 32:
            break
    if labels:
        return _Row(quote, focus, labels, offsets, _source(event, data, quote))
    return None


def _supported(rows, ids):
    """A second independent original is required even for a model-selected term."""
    if len(ids) < 2:
        return False
    first = rows[min(ids)].source
    return any(first.isdisjoint(rows[uid].source) for uid in ids)


def _near(row, parent, child):
    start, end = row.offsets[parent], row.offsets[child]
    return 0 <= end - start <= 24 and not _BREAK.search(row.quote, start, end)


def _refine(rows):
    """Find shared literal families and narrower terms within one scope."""
    labels, members = {}, defaultdict(set)
    for uid, row in rows.items():
        for key, word in row.labels.items():
            labels.setdefault(key, word)
            members[key].add(uid)
    active = {term for term, ids in members.items() if _supported(rows, ids)}
    families = defaultdict(set)
    for term in active:
        for p in rows[min(members[term])].labels:
            if p in active and (term.startswith(p) or term.endswith(p)) and members[term] < members[p]:
                families[p].add(term)
    options = []
    for term in active:
        ids = members[term]
        # A more general heading needs additional evidence outside this child.
        # A non-literal parent must precede it nearby in every original.
        parents = [p for p in rows[min(ids)].labels if p in active and p not in _DETAIL
                   and ids < members[p] and (term in families[p]
                                             or all(_near(rows[uid], p, term) for uid in ids))]
        parent = min(parents, key=lambda p: (term not in families[p], -len(families[p]),
                                             not term.startswith(p), len(members[p]), -len(p), p),
                     default="")
        if not parent and term in _DETAIL:
            continue
        route = (parent, term) if parent else (term,)
        focus = sum(rows[i].focus in route for i in ids)
        score = (not parent, not focus, -len(term), -focus, -len(ids), route)
        options.append((score, route, ids))

    # Reserve at most two non-overlapping routes per card. Reject a new
    # leaf if the capacity limit would leave only one supporting record.
    chosen = defaultdict(list)
    for _, route, ids in sorted(options):
        available, covered = set(), set()
        for uid in ids:
            if any(path[:len(route)] == route for path in chosen[uid]):
                covered.add(uid)
            elif len(chosen[uid]) < 2 and not any(
                    x in y or y in x for path in chosen[uid] for x in path for y in route):
                available.add(uid)
        if available and _supported(rows, available | covered):
            for uid in available:
                chosen[uid].append(route)
    return {uid: [[labels[key] for key in route] for route in paths] for uid, paths in chosen.items()}


def routes(cards, plans):
    """Return one fresh list per id. No write, model call or retained cache."""
    result = {uid: [] for uid in cards}
    scopes = defaultdict(dict)
    for uid in sorted(cards):
        card = cards[uid]
        if uid != card.get("id") or not closed_eligible(card, plans.get(uid)):
            continue
        data = card["astra"]
        quote = _MARK.sub("。", data["quote"]).strip()
        if not horizon_taxonomy._live(dict(card, title="", body=quote), plans[uid]):
            continue
        paths = result[uid]
        if data.get("domain"):
            paths.append(["知识分类", data["domain"]])
            scope = _scope(card, plans[uid], data, quote)
            if scope and (row := _terms(quote, data, card["event"])):
                scopes[scope][uid] = row
        if data.get("applies"):
            paths.append(["资料用途", data["applies"]])
        if data.get("role"):
            paths.append(["历史资料", "原文性质", data["role"]])
        if data.get("period"):
            paths.append(["历史资料", "原文时效", data["period"]])
    # Studio addresses directories by visible path. Do not merge namesakes
    # across projects or branches, or expose private branch names.
    seen, routes_by_id = defaultdict(set), {}
    for scope, rows in scopes.items():
        for uid, topics in _refine(rows).items():
            routes_by_id[uid] = scope, topics
            for topic in topics:
                seen[scope[:2], scope[-1], normalize(topic[0])].add(scope)
    for uid, (scope, topics) in routes_by_id.items():
        paths = [result[uid][0] + topic for topic in topics
                 if len(seen[scope[:2], scope[-1], normalize(topic[0])]) == 1]
        if paths:
            result[uid][:1] = paths
    return result
