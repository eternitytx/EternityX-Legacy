"""Owner-local, read-time project clues from already authorized Astra paragraphs.

Only the curator's private view consumes this overlay. An analysis, an inferred
name, a migration batch or a document date can never certify an event.
"""
from collections import defaultdict
from datetime import date
import re

import agent_routing
import catalog_classify
import curator_discovery as local
import curator_graph as graph
import evolution
import project_activity as activity
import project_discovery
import project_evidence
import project_identity as identity
from ranking import normalize


# A distinctive work product can occur in the document title even when the
# cited paragraph is about just one component. A workflow without a name must
# recur literally in the evidence and carry its own objective or decision.
_PRODUCT = re.compile(
    r"([一-鿿A-Za-z0-9][一-鿿A-Za-z0-9 _-]{0,33}?(?:工作台|工作流|知识库|知识站|看板|"
    r"仪表盘|管理器|工具包|登记簿|小程序|服务端|客户端|门户|平台|系统|网站|应用|插件|助手|项目)+)")
_FLOW = re.compile(r".{2,}(?:流程|排班|排期|复盘|巡检|审校|归档|回访|培训|核算|同步|调度|监测|迁移|整理|追踪|评估)$")
_BARE = re.compile(r"[A-Z][a-zA-Z]{3,19}$")
# A literal subject preceding work can refer to a declared subflow or
# alias even when the analysis selected an unrelated (or empty) subject.
_LITERAL = re.compile(r"^(?:已完成|已实现|关于|针对|继续|在|为)?([一-鿿]{2,16}?)"
                      r"(?=的|目标是|已(?:实现|完成|通过|新增|上线|修复)|"
                      r"决定|采用|必须|需要|下一步|回归通过|测试通过|[：:，,·])")
_ROLE_ONLY = {"个人偏好", "适用范围待核实"}
_OBJECTIVE = re.compile(r"目标|(?<!项)目的|旨在|用于|要解决|为了解决|致力于|长期维护|持续(?:跟进|维护|更新|改进)|"
                        r"\b(?:goal|objective|aims? to|designed to)\b", re.I)
_DECISION = re.compile(r"决定|决策|敲定|确定采用|确认采用|选定|约定|改用|改为|统一使用|采用|沿用|定为|\bdecided\b", re.I)
_CHANGE = re.compile(r"纠正|改版|变更|改用|改为|改成|调整为|替代|取代|迁移|切换为|更新为|更正|回退|回滚")
_RULE = re.compile(
    r"规则|规范|标准|必须|限制为|原则上|不得|不允许|禁止|不能|不要|只允许|仅允许|只能|统一按|"
    r"一律|默认|始终|优先|每次|保留|务必|逐项|逐条|按需|应当|需先|先.{1,24}再|"
    r"\b(?:must|should|always|only|never|avoid|required|do not|keep|ensure)\b", re.I)
_HANDOFF = re.compile(r"交接|接手|移交|交付说明|接续")
_PROGRESS = re.compile(r"已(?:经)?(?:完成|新增|支持|实现|接入|修复|开发|改造|更新|构建|集成|整理|适配|交付)|完成了|构建成功|"
                       r"\b(?:implemented|completed|integrated|fixed)\b", re.I)
_TEST = re.compile(project_evidence._OUTCOME["tested"].pattern + r"|\b(?:tests? passed|passed (?:the )?tests?)\b", re.I)
_RELEASE = re.compile(r"已(?:正式)?(?:上线|投产|发布)|(?:生产|正式)(?:环境)?(?:部署|上线|发布)(?:已)?成功|"
                      r"\b(?:released|deployed to production)\b", re.I)
_ACCEPT = re.compile(r"已(?:完成|通过)?验收|验收(?:已)?通过|\b(?:acceptance passed|accepted by (?:the )?user)\b", re.I)
_SCOPE = re.compile(r"范围|用途|需求|边界|面向|限于|仅限|仅用于|适用于|只处理|只包含")
_ARCH = re.compile(r"架构|技术栈|数据库|接口|服务器|客户端|服务端|运行环境|组件|依赖")
_TYPES = (
    ("目标", _OBJECTIVE), ("范围", _SCOPE), ("架构", _ARCH), ("决策", _DECISION), ("规则", _RULE),
    ("进展", _PROGRESS), ("测试", _TEST),
    ("上线", _RELEASE), ("验收", _ACCEPT), ("变更", _CHANGE), ("交接", _HANDOFF),
)
_STAGE = {"决策": "decided", "进展": "implemented", "测试": "tested", "上线": "released", "验收": "accepted"}


# A document can be a constraint on one component, without claiming the
# component has shipped. Only the cited paragraph supplies these work cues.
_WORK = {
    "资料收集": r"收集|采集|抽取|原始资料|数据源|取数|上传|导入|输入项|原始文件|\b(?:input|import|upload|collect)\b",
    "数据处理": r"匹配|合并|去重|清洗|脱敏|汇总|统计|计算|归类|字段|筛选|排序|映射|\b(?:merge|deduplicate|filter)\b",
    "质检": r"质检|抽检|抽查|审核|复核|复查|判定|评分|扣分|打分|申诉|复盘|核对|\b(?:qa|audit|review|score|scoring)\b",
    "培训": r"培训|考核|出题|题目|试题|选项|答案|课件|讲义|课程|学员|教材|教学|考试|\b(?:training|exam|quiz|lesson)\b",
    "内容制作": r"话术|文案|排版|标题|插图|图表|措辞|撰写|素材|摘录|校对|翻译|示意图|\b(?:copywriting|wording|layout)\b",
    "排期": r"排期|排班|排程|日程|班次|截止时间|交付时间|周期|\b(?:schedule|scheduling|deadline)\b",
    "功能组件": r"模块|前端|后端|页面|面板|界面|交互|插件|组件|数据库|接口|服务端|客户端|脚本|部署|配置|"
              r"\b(?:backend|frontend|module|component|api|server|client|dashboard)\b",
    "交付物": r"交付物|清单|模板|报告|纪要|课件|讲义|题库|试卷|表格|报表|日报|周报|台账|反馈单|知识条目|"
             r"原型|设计稿|安装包|文档|产出|输出|导出|归档|\b(?:deliverables?|template|report|output|export|handoff)\b",
}
_WORK = {label: re.compile(pattern, re.I) for label, pattern in _WORK.items()}
_PROCESS = re.compile(r"流程|工作流|步骤|执行|检查|整理|维护|操作|制作|提交|生成|交付|核验|验收|填写|标注|发布|"
                      r"\b(?:workflow|process|prepare|generate|submit|validate|deliver)\b", re.I)
_CONSUMER = re.compile(r"商品|单价|售价|零售价|折扣|续航|电池容量|降噪|充电|颜色|尺寸|参数|保修|型号|材质|佩戴|购买")
_FILE = re.compile(r"[^\s，。；、]{1,80}\.(?:md|txt|pdf|docx?|pptx?|xlsx?|csv|json|png|jpe?g)(?![a-zA-Z0-9])", re.I)
_BOUNDARY = re.compile(r"(?:[：:｜|·/，,、【】《》「」()（）\[\]\n]|\s+[-–—]\s+)")
_WORK_NAME = re.compile(r"([一-鿿]{2,9}?(?:纪要|日报|周报|回放|培训|训练题|质检|巡检|回访|排班|报告))")
_BLOCK = ("locked", "manual", "excluded", "conflict", "conflicts", "rejected", "revoked", "withdrawn")


def components(text):
    return {label for label, pattern in _WORK.items() if pattern.search(text)}


def source_date(card):
    value = (card.get("astra") or {}).get("source_date")
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    return ""


def paragraph(card):
    """An Astra card can use only its cited paragraph, never a title fallback."""
    a = card.get("astra") or {}
    quote = a.get("quote")
    if (type(a.get("evidence")) is int and a["evidence"] > 0 and isinstance(quote, str)
            and a.get("lifecycle") not in ("expired", "core") and a.get("period") != "已废弃"
            and not a.get("labels_only") and a.get("branch_verified") is not False):
        return quote.strip()
    return ""


def clues(text):
    """Labels for historical evidence, never changes to a project's stage."""
    labels = set()
    for clause in re.split(r"[。；;！!\n]", text):
        if not clause or activity._CONDITION.search(clause) or re.search(r"\b(?:if|unless|when|once)\b", clause, re.I):
            continue
        for label, pattern in _TYPES:
            if not pattern.search(clause):
                continue
            if label in _STAGE:
                stage = _STAGE[label]
                if project_evidence._milestone_denied(stage, clause, clause):
                    continue
                if not any(pattern.search(part) and not project_evidence._NEGATIVE.search(part)
                           and not project_evidence._UNCERTAIN.search(part)
                           and not activity._OPEN["todos"].search(part)
                           for part in re.split(r"[,，]", clause)):
                    continue
            labels.add(label)
        if not activity._NO_OPEN.search(clause) and not _OBJECTIVE.search(clause):
            for field, label in (("todos", "待办"), ("blockers", "问题")):
                if activity._OPEN[field].search(clause) and not activity._CLOSED[field].search(clause):
                    labels.add(label)
    return labels


def fingerprint(text):
    # Preserve numeric punctuation, signs and units in otherwise identical claims.
    text = normalize(text).replace("已经", "已").rstrip("。.!！ ")
    return re.sub(r"[^\w+./%=-]+", "", text)


_key = identity.key


def _name(title, quote, subject, hint, declarations):
    """Prefer a bounded work name to a feature or unqualified model tag."""
    labels = {}
    declared = {_key(label) for _, label in declarations}
    material = title + "\n" + quote
    # The old index is a spelling hint only. Require the same bounded text in
    # this revision. Do not recover a redacted or absent name from the hint.
    hint_key = _key(hint) if isinstance(hint, str) else ""
    for line in (title, quote):
        for part in re.split(r"[，,。；;\n]|和|与|以及|对接|接入|来自|迁移到", line)[1:]:
            other = _PRODUCT.match(part.strip())
            if other:
                label = other[1].removesuffix("项目").strip()
                key = _key(label)
                if key and key not in declared:
                    labels.setdefault(key, label)
        lead = local._LEAD.sub("", line.strip(" #*\t"), count=1)
        match = (project_discovery.EXPLICIT.match(lead) or project_discovery.PREFIX.match(lead)
                 or _PRODUCT.match(lead))
        if match:
            name = match[1].removesuffix("项目").strip()
            key = _key(name)
            if key and key not in declared:
                labels.setdefault(key, name)
        for explicit in project_discovery.EXPLICIT.finditer(line):
            key = _key(explicit[1])
            if key and key not in declared:
                labels.setdefault(key, explicit[1])
        for token in identity.tokens(line, lead):
            key = _key(token)
            if key not in declared and not any(graph._mentions(key, label) for label in labels):
                labels.setdefault(key, token)
    # An index hint may preserve an exact spelling in an otherwise unnamed
    # document. It cannot shorten a product name or a repository suffix.
    if (not labels and len(hint_key) >= 4 and hint_key not in declared
            and (_WORK_NAME.fullmatch(hint) or _FLOW.fullmatch(hint) or _PRODUCT.fullmatch(hint))
            and graph._mentions(hint_key, material) and not _FILE.search(hint)):
        labels[hint_key] = hint
    if labels:
        if len(labels) > 1:
            return "", ""
        return next(iter(labels.values())), "name"
    if not _FILE.search(title):
        for part in _BOUNDARY.split(title):
            match = _WORK_NAME.match(part.strip())
            if match and _key(match[1]):
                return match[1], "workflow"
    literal = _LITERAL.match(quote)
    if literal and _key(literal[1]) and _FLOW.fullmatch(literal[1]):
        return literal[1], "flow"
    if not _key(subject) or subject not in quote:
        return (literal[1], "reference") if literal and _key(literal[1]) else ("", "")
    if _PRODUCT.fullmatch(subject) or identity._TOKEN.fullmatch(subject):
        return subject.removesuffix("项目"), "name"
    if _FLOW.fullmatch(subject):
        return subject, "flow"
    if _BARE.fullmatch(subject) and graph._mentions(normalize(subject), title):
        return subject, "subject"
    if graph._mentions(normalize(subject), title) and re.fullmatch(r"[一-鿿]{2,12}", subject):
        # A repeated literal phrase can describe a sustained objective.
        # Short nouns can only match an explicit name or declared alias.
        return subject, "objective" if len(subject) >= 4 else "reference"
    return (literal[1], "reference") if literal and _key(literal[1]) else ("", "")


def _entry(card, plan):
    a = card.get("astra") or {}
    prior = plan.get("project") or {}
    if (card["metadata"] or not all(graph._scope(card)[:2]) or not a
            or any(r.get(k) for r in (card, plan, prior) for k in _BLOCK)
            or prior.get("state") in ("reject", "rejected", "excluded")
            or plan.get("decision") == "reject"
            or (plan.get("brain") or {}).get("action") in ("hold", "reject", "review")
            or card["event"].get("source") in ("model", "assistant")
            or card.get("decision") or card.get("record") or card.get("explicit")):
        return
    quote = paragraph(card)
    if not quote or not local._usable(dict(card, body=quote), plan):
        return
    title = evolution._BRANCH.sub(" ", card["title"]).strip()
    text = evolution._BRANCH.sub(" ", quote).strip()
    hint = a.get("project_hint") if isinstance(a.get("project_hint"), str) else ""
    visible = identity.visible(_FILE.sub(" ", text))
    plain, declarations = identity.declarations(visible)
    heading = identity.visible(_FILE.sub(" ", title))
    name, kind = _name(heading, plain, a.get("subject", ""), hint, declarations)
    if not name:
        return
    key = _key(name)
    if declarations:
        plain, bound = identity.declarations(visible, name)
        if bound != declarations:
            return
    explicit = any(project_discovery.PREFIX.match(line) or project_discovery.EXPLICIT.search(line)
                   for line in (heading, plain))
    hints = {normalize(h) for h in card.get("project_keys", ()) if h}
    hint_match = normalize(hint) == key and graph._mentions(key, title + "\n" + text)
    # Even a matching project hint cannot turn a filename into a witness.
    in_quote = graph._mentions(key, plain)
    if not in_quote and (_FILE.search(title) or not graph._mentions(key, heading)):
        return
    if (not key or hints - {key, local._SUFFIX.sub("", key)}
            or prior.get("name") and normalize(prior["name"]) != key
            or catalog_classify._other_project(normalize(title + "\n" + text), key)):
        return
    # Strip the name before testing for work. A deployment dashboard is not
    # proof of a deployment, and an interface name is not an implementation.
    rest = re.sub(r"\(\s*\)", " ", normalize(plain)).replace(key, " ")
    proof = fingerprint(rest)
    labels = clues(rest)
    tasks = {i for i, p in enumerate(local._TASKS) if p.search(rest)}
    parts = components(rest)
    procedural = bool(_PROCESS.search(rest))
    if (len(proof) < 4 or not (labels or tasks or parts or procedural)) and not (in_quote and declarations):
        return
    event = card["event"]
    allowed = (bool(a.get("origin_id") or event.get("source_event"))
               and a.get("role") not in ("偏好", "待核实") and a.get("period") != "需复核"
               and a.get("applies") not in _ROLE_ONLY and not a.get("project_route")
               and (not a.get("isolated") or in_quote)
               and not (a.get("domain") == "产品与设备" and not procedural and not parts & {"质检", "培训", "交付物"})
               and not (_CONSUMER.search(rest) and not parts & {"质检", "培训", "交付物", "内容制作"}))
    decision = _DECISION.search(rest)
    target = rest[:decision.start()].strip(" 的:：") if decision else ""
    if not re.fullmatch(r"[一-鿿a-z0-9]{2,16}", target) or target in ("当前", "已经", "最终", "后续"):
        target = ""
    # Semantic role is a second signal, never a substitute for work in the paragraph.
    directive = bool("规则" in labels or a.get("role") == "规则" and (parts or procedural))
    outputs = {m[0] for pattern in _WORK.values() for m in pattern.finditer(rest)}
    return dict(uid=card["id"], name=name, kind=kind, key=key, text=text, claim=rest.strip(), target=target,
                in_quote=in_quote, hint=hint_match, directive=directive, procedural=procedural,
                parts=parts, outputs=outputs,
                domain=a.get("domain"), role=a.get("role"), proof=proof, labels=labels,
                tasks=tasks, explicit=explicit, declarations=declarations if in_quote and kind == "name" else [],
                allowed=allowed, prior=prior)


def _independent(a, b):
    return (a["allowed"] and b["allowed"] and a["source"] != b["source"]
            and (not a["proof"] or not b["proof"] or
                 a["proof"] not in b["proof"] and b["proof"] not in a["proof"]))


def _workflow(a, b):
    """Corroborate recurring work, including complementary normative documents."""
    if not all(r["kind"] in ("name", "flow", "workflow") for r in (a, b)):
        return False
    if not (a["in_quote"] or b["in_quote"] or a["hint"] and b["hint"]):
        return False
    # Each paragraph contributes an operation, component or deliverable.
    # Plain product mentions and bare titles cannot be witnesses.
    if not all(r["parts"] or r["procedural"] or r["labels"] & {"目标", "交接"} for r in (a, b)):
        return False
    if not any(r["directive"] or r["procedural"] or r["labels"] & {"目标", "交接"} for r in (a, b)):
        return False
    if a["kind"] != "name" or b["kind"] != "name":
        if not a["domain"] or a["domain"] != b["domain"] or a["domain"] in ("个人习惯", "其他"):
            return False
    if a["parts"] != b["parts"]:
        return True
    # Two checklists may constrain separate named substeps in the same
    # workflow. A second phrasing of one obligation is insufficient.
    return bool(a["directive"] and b["directive"] and a["outputs"] - b["outputs"]
                and b["outputs"] - a["outputs"])


def _pair(a, b):
    sa, sb = (r["labels"] - {"范围", "架构"} for r in (a, b))
    if "reference" in (a["kind"], b["kind"]) and "name" not in (a["kind"], b["kind"]):
        return False
    if "flow" in (a["kind"], b["kind"]) or "name" not in (a["kind"], b["kind"]):
        if (not a["domain"] or a["domain"] in ("其他", "个人习惯") or a["domain"] != b["domain"]
                or not (sa | sb) & {"目标", "决策"} or (sa == sb and a["role"] == b["role"])):
            return False
    if "objective" in (a["kind"], b["kind"]) and "name" not in (a["kind"], b["kind"]):
        if "目标" not in sa | sb or not (sa | sb) & {"进展", "测试", "变更", "交接"}:
            return False
    # A role switch by itself is never corroboration. Distinct phases or
    # different work under an explicit goal/decision can corroborate a name.
    if not (sa | sb) & {"目标", "决策", "进展", "测试", "上线", "验收", "变更"}:
        return False
    if sa != sb and (sa or a["tasks"]) and (sb or b["tasks"]):
        return True
    if "决策" in sa & sb and a["target"] not in b["target"] and b["target"] not in a["target"]:
        return True
    return bool((sa | sb) & {"目标", "决策", "进展", "变更"} and a["tasks"] and b["tasks"]
                and a["tasks"] != b["tasks"] and not a["tasks"] & b["tasks"])


_REASONS = {
    "phase": "不同原始资料的工作阶段相互印证，仅整理为私人历史档案",
    "workflow": "同名工作有互补的操作规范、组件或交付物，仅整理为私人历史档案",
    "alias": "原段明确声明别名，另有独立的同名工作依据",
    "subflow": "原段明确列出子流程，另有独立的同名工作依据",
    "ambiguous": "同一标识有多个原文归属，保留候选待核对",
    "insufficient": "同一工作有多条历史线索，独立依据不足或需要核对",
}


def _proposal(cards, row, name, kind, witnesses, linked):
    refs = [dict(id=r["uid"], revision=cards[r["uid"]]["revision"]) for r in (row, *witnesses)]
    signals = sorted(row["labels"] | row["parts"])
    reason = _REASONS[kind]
    if not linked and kind in ("alias", "subflow"):
        reason = "原段有明确别名，项目关联待核对" if kind == "alias" else "原段提到子流程，所属项目待核对"
    return dict(name=name, state="linked" if linked else "candidate", auto=True,
                supports=[r["uid"] for r in witnesses], reason=reason,
                basis=dict(kind=kind, signals=signals, refs=refs))


def _corroborate(cards, row, source, group):
    """Bind the declaration and two distinct named witnesses, if possible."""
    if not row["domain"] or row["domain"] in ("其他", "个人习惯") or row["domain"] != source["domain"]:
        return
    witnesses = [r for r in group if r["in_quote"] and row["domain"] == r["domain"]
                 and _independent(row, r) and (r is source or _independent(source, r))]
    if len(witnesses) < 2:
        return
    # Once the exact subjects have been established, compare claims without
    # their different spellings. A contradictory decision stays a candidate.
    material = [dict(cards[r["uid"]], body=r["claim"]) for r in (row, *witnesses)]
    if 1 in agent_routing._conflicts(material, {"findings": []}):
        return
    literal = dict(row, kind="name")
    for first in witnesses:
        if not (_pair(literal, first) or _workflow(literal, first)):
            continue
        peer = next((r for r in witnesses if _independent(first, r)
                     and (_pair(first, r) or _workflow(first, r))), None)
        if peer:
            return [source] + [r for r in (first, peer) if r is not source]


def _bridges(cards, groups, names, aliases, group, rows, links, candidates):
    """Only direct, unambiguous declarations can connect differently named work.

    A single declaration nominates a candidate. Automatic membership needs
    both an independent pair under the original name and the additional
    literal work reference. No previous proposal participates in this test.
    """
    targets = aliases[group]
    for row in rows:
        if (not row["allowed"] or not row["in_quote"] or row["prior"]
                or row["declarations"] or row["explicit"]):
            continue
        choices = []
        for target, anchors in sorted(targets.items()):
            if target in aliases:
                continue  # No alias chains or cycles.
            valid = [(kind, anchor) for kind, anchor in anchors if _independent(row, anchor)]
            if not valid:
                continue
            kind, anchor = valid[0]
            peers = [anchor]
            if len(targets) > 1:
                kind = "ambiguous"
            else:
                for relation, source in valid:
                    proven = _corroborate(cards, row, source, groups[target])
                    if proven:
                        kind, peers = relation, proven
                        break
            choices.append(_proposal(cards, row, names[target], kind, peers, len(peers) >= 2))
        if len(choices) > 1:
            candidates[row["uid"]] = choices
        elif choices and len(targets) == 1:
            links[row["uid"]] = choices[0]


def discover_with_candidates(cards, plans):
    """Compute the private single-name overlay and unresolved alternatives once."""
    groups, sources = defaultdict(list), defaultdict(dict)
    for uid in sorted(cards):
        card = cards[uid]
        if uid not in plans or uid != card["id"]:
            continue
        row = _entry(card, plans[uid])
        if row:
            scope = graph._scope(card)
            groups[scope, row["key"]].append(row)
            keys = identity.source_keys(card)
            if row["proof"]:
                keys.add(("proof", row["key"], row["proof"]))
            sources[scope][uid] = keys
    copies = {scope: identity.source_groups(keys) for scope, keys in sources.items()}
    aliases, names = defaultdict(lambda: defaultdict(list)), {}
    for group, rows in groups.items():
        scope, key = group
        material = [dict(cards[r["uid"]], body=r["text"]) for r in rows]
        blocked = agent_routing._conflicts(material, {"findings": []})
        for n, row in enumerate(rows, 1):
            row["source"] = copies[scope][row["uid"]]
            if n in blocked:
                row["allowed"] = False
            if row["allowed"]:
                for kind, label in row["declarations"]:
                    alias = _key(label)
                    if alias and alias != key:
                        aliases[scope, alias][group].append((kind, row))
        names[group] = next((r["prior"]["name"] for r in rows if r["prior"].get("state") == "linked"
                             and r["prior"].get("name")),
                            next((r["name"] for r in rows if r["hint"]), rows[0]["name"]))

    links, candidates = {}, {}
    for group, rows in groups.items():
        if group in aliases:
            _bridges(cards, groups, names, aliases, group, rows, links, candidates)
            continue
        if (len(rows) < 2 or all(r["kind"] == "reference" for r in rows)
                or all(r["kind"] == "objective" for r in rows) and not any("目标" in r["labels"] for r in rows)):
            continue
        for row in rows:
            if row["prior"].get("state") == "linked":
                continue
            viable = [r for r in rows if _independent(row, r)]
            peer = next((r for r in viable if _pair(row, r)), None)
            kind = "phase"
            if not peer:
                peer = next((r for r in viable if _workflow(row, r)), None)
                kind = "workflow"
            if not peer and row["prior"]:
                continue
            witness = peer or next(r for r in rows if r is not row)
            links[row["uid"]] = _proposal(cards, row, names[group], kind if peer else "insufficient",
                                           [witness], bool(peer))
    return links, candidates


def discover(cards, plans):
    """Return a sparse, deterministic overlay. No inferred link is an input."""
    return discover_with_candidates(cards, plans)[0]


def project_candidates(cards, plans):
    """Return only unresolved multi-project evidence, never a chosen project."""
    return discover_with_candidates(cards, plans)[1]
