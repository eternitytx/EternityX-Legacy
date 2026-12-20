"""Local, reversible project suggestions over one authorized curator snapshot.

Return a sparse overlay. Never write a card, copy its prose into a reason,
use a prior automatic suggestion as evidence, or follow aliases transitively.
"""
from collections import defaultdict
import re

import agent_routing
import automatic
import curator_graph as graph
import evolution
import project_discovery
import project_evidence
import project_links
from ranking import normalize

# A work identifier must occupy a subject position. Products mentioned in the
# middle of a reference, model numbers and isolated feature words are not names.
_LEAD = re.compile(r"^(?:(?i:for)\s+|关于|针对|在|继续|为)?[【《「\[]?\s*")
_CODE = re.compile(r"([A-Za-z][A-Za-z0-9]{1,19}(?:[-_][A-Za-z0-9]{2,16})+|"
                   r"[A-Z][a-z0-9]+(?:[A-Z][A-Za-z0-9]+)+)(?![a-zA-Z0-9_-])")
_WORK = re.compile(r"([一-龥A-Za-z0-9]{2,14}?(?:工作台|管理系统|工具包|知识站|知识库|工作流|看板|"
                   r"服务端|仪表盘|平台|小程序|门户|项目))")
_UNSAFE = re.compile(r"或许|设想|如果|假定|据说|推测|待确认|待核|待定|未经验证|可能|建议|不确定|"
                     r"作废|取消关联|误归|仅供参考|示例|转述|助手建议|模型生成|自动摘要|多个项目|跨项目|"
                     r"(?i:\b(?:maybe|if|hypothetical|unverified|example|speculative)\b)")
_TASKS = (
    r"排期|日程|排班|排程|里程碑|截止|交付时间|\bschedul(?:e|ing)\b",
    r"改版|界面|交互|布局|原型|样式|\bui\b|redesign",
    r"评测|测评|评估|评审|资料整理|调研|\bbenchmark",
    r"产品事实|产品资料|知识条目|口径|话术|文案|内容维护|product facts?",
    r"构建|实现|代码|组件|接口|架构|开发|编译|重构|\bbuild\b",
    r"回归|验收|联调|测试|校验|修复|缺陷|\btest",
    r"部署|迁移|发布|上线|运维|回滚|\bdeploy",
    r"规则|工作流|操作流程|归档|数据处理|导入|导出|培训|需求",
)
_TASKS = tuple(re.compile(p, re.I) for p in _TASKS)
_SUFFIX = re.compile(r"(?:工作台|管理系统|工具包|知识站|知识库|工作流|看板|服务端|仪表盘|平台|小程序|门户|项目)$")


def _key(name):
    key = graph._name(name)
    base = _SUFFIX.sub("", key)
    if (not base or evolution._GENERIC_CN.fullmatch(base) or project_discovery.SKIP.fullmatch(base)
            or re.fullmatch(r"(?:ui|app|api|web|产品|测试|日常|内部|通用|工作|默认|本地|用户|临时|公司)", base)
            or re.match(r"^(?:完成|新增|优化|修复|使用|创建|更新|修改|调整|支持|需要)", key)):
        return ""
    if "-" in key or "_" in key:
        parts = re.split("[-_]", key)
        if (parts[-1].isdigit() or project_discovery.SKIP.fullmatch(parts[0])
                or all(p in evolution._GENERIC or p.isdigit() for p in parts)):
            return ""
    return key


def _leads(text):
    for line in text.splitlines():
        lead = _LEAD.sub("", line.strip(" #*\t"), count=1)
        match = _CODE.match(lead) or _WORK.match(lead) or project_discovery.EXPLICIT.match(lead)
        if match:
            name = match[1].removesuffix("项目").strip()
            if _key(name):
                yield name


def _usable(card, plan):
    if (not graph._valid(card) or card.get("locked") or plan.get("locked")
            or card.get("conflict") or card.get("conflicts") or card["bucket"] == "review"
            or plan.get("model") in ("declined", "conflict", "pending", "queued", "rejected")
            or set(plan.get("steps", ())) & {"hold", "review", "reject", "locked"}
            or bool(plan.get("metadata", card["metadata"])) != card["metadata"]):
        return False
    _, text = graph._fields(card)
    stated = project_evidence.branch_of(dict(title="", body=text))
    return (stated in ("", card["branch"]) and not _UNSAFE.search(text)
            and not project_links._EXCLUDE.search(text) and not evolution._ATTRIBUTION.search(text)
            and not automatic._TENTATIVE.search(text) and not automatic._OVERRIDE.search(normalize(text))
            and not agent_routing._DANGER.search(normalize(text)))


def _work(card, name, alias):
    """Return the primary work type and replay fingerprints, never from metadata."""
    event = card["event"]
    if card["metadata"] or not event.get("occurred") or event.get("source") in ("model", "assistant"):
        return None
    body = normalize(card["body"])
    text = normalize(card["title"]) + "\n" + body
    for marker in (name, alias):
        if marker:
            text, body = text.replace(marker, " "), body.replace(marker, " ")
    fingerprint = re.sub(r"[\W_]+", "", body)
    if len(fingerprint) < 4:
        return None
    task = next((i for i, pattern in enumerate(_TASKS) if pattern.search(text)), None)
    if task is None:
        return None
    replay = {event[k] for k in ("id", "batch", "source_event") if event.get(k)}
    return task, event["occurred"], fingerprint, replay


def _independent(a, b):
    return (a[0] != b[0] and a[1] != b[1] and a[2] != b[2] and not a[3].intersection(b[3]))


def _group(cards, plans):
    # Only a direct subject may declare an alias. Multiple destinations for
    # one alias remain unresolved even when one has many more mentions.
    names, sources, anchors = {}, {}, defaultdict(lambda: defaultdict(list))
    protected = set()
    for uid, card in cards.items():
        plan = plans[uid]
        prior = plan.get("project") or {}
        official = "" if card["metadata"] else (card.get("record") or {}).get("topic") or (
            card["topic"] if card["explicit"] else "")
        if official or prior.get("state") == "linked" and not prior.get("auto"):
            protected.add(uid)
        text = evolution._BRANCH.sub(" ", graph._fields(card)[1])
        titles = set(_leads(text))
        if official:
            titles.add(official)
        keys = {_key(t) for t in titles}
        if "" in keys or len(keys) > 1:
            continue
        key = next(iter(keys), "")
        if key:
            names.setdefault(key, official or sorted(titles)[0])
        sources[uid] = key, text
        if key and not card["metadata"]:
            for value in project_links._ALIAS.findall(text):
                alias = _key(value)
                if alias and alias != key:
                    anchors[alias][key].append(uid)

    groups = defaultdict(list)
    for uid, (key, text) in sources.items():
        alias, witness = "", ""
        hits = [a for a in anchors if graph._mentions(a, text) and uid not in anchors[a].get(key, ())]
        if hits:
            if len(hits) != 1 or len(anchors[hits[0]]) != 1:
                continue
            alias = hits[0]
            target = next(iter(anchors[alias]))
            if key and key not in (alias, target):
                continue
            key, witness = target, anchors[alias][target][0]
        if not key:
            continue
        card = cards[uid]
        if not card["metadata"]:
            hints = {normalize(h) for h in card.get("project_keys", ()) if h}
            if hints - {key, alias, _SUFFIX.sub("", key)}:
                continue
        groups[key].append((uid, witness, _work(card, key, alias)))

    for key, rows in groups.items():
        if len(rows) < 2:
            continue
        group_ids = {uid for uid, _, _ in rows}
        blocked = agent_routing._conflicts(
            [cards[uid] for uid, _, _ in rows if not cards[uid]["metadata"]], {"findings": []})
        if blocked:
            continue
        bridges = {uid: witness for uid, witness, _ in rows}
        evidence = [(uid, proof) for uid, witness, proof in rows if proof and (not witness or witness in group_ids)]
        for uid, witness, proof in rows:
            if uid in protected or witness and witness not in group_ids:
                continue
            peer = next((other for other, value in evidence if other != uid and proof
                         and _independent(proof, value)), None)
            supports = [witness] if witness else []
            if peer:
                for ref in (peer, bridges[peer]):
                    if ref and ref != uid and ref not in supports:
                        supports.append(ref)
            if not supports:
                supports = [other for other, _, _ in rows if other != uid][:2]
            linked = bool(peer)
            yield uid, dict(name=names[key], state="linked" if linked else "candidate", auto=True,
                            supports=supports, reason="同名工作在不同时间有独立的跨事项证据" if linked
                            else "重复名称或别名提供线索，独立证据不足，待核对")


def discover(cards, plans):
    """Build only additional associations within one owner, space and exact branch."""
    scopes = defaultdict(dict)
    for uid in sorted(cards):
        card = cards[uid]
        if uid in plans and uid == card["id"] and _usable(card, plans[uid]):
            scopes[graph._scope(card)][uid] = card
    return {uid: proposal for group in scopes.values() for uid, proposal in _group(group, plans)}
