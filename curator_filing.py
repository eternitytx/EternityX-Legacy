"""Private directory projections over one authorized snapshot, without I/O."""
from collections import defaultdict
from hashlib import blake2s
import re
import unicodedata

import atlas
import curator_graph as graph
import evolution
import project_discovery

_KIND = dict(preference="偏好", decision="决策", experience="经验", entity="实体", event="事件", fact="事实")
_ROLES = {label for label, _ in project_discovery.FACETS}
_STOP = re.compile(
    r"项目|分支|任务|记录|会议|总结|报告|纪要|问题|方案|更新|调整|优化|测试|修复|"
    r"确认|完成|进度|说明|需求|工作|相关|关于|今天|本周|使用|需要|决定|采用|"
    r"配置|结果|比较|检查|经验|复盘|验证|失败|通过|已经|我们|[的与和及在是已了将请我]")
_TERM = re.compile(r"[一-鿿]{4,}|[a-z]{5,20}")
_DETAIL = re.compile(r"观测|监测|预测|校准|标定|识别|分析|优化|采样|测量|追踪|复测|调试|排障|复盘|回归|验证")
_RISK = re.compile(r"密码|口令|令牌|私钥|密钥|凭证|授权码|手机号|身份证|联系人|住址|"
                   r"rka_|token|password|secret|cookie|bearer|sk-|[a-f0-9]{12,}", re.I)


def _private(text, *, calendar=False):
    # Suppress only a valid, delimited calendar day for the broad phone-like
    # number heuristic. Check credentials, paths and attribution on the original.
    checked = atlas._CALENDAR.sub(atlas._calendar, text) if calendar else text
    return bool(atlas.PRIVATE.search(checked)) or any(p.search(text) for p in (
        atlas.CREDENTIAL, atlas.NETWORK, atlas.PATH, evolution._ATTRIBUTION, _RISK))


def _scope(card):
    e = card["event"]
    return e.get("project"), e.get("owner"), card["branch"]


def _terms(text):
    # Bounded noun prefixes allow two independently worded titles to agree
    # without mining every possible substring of a long note.
    clean = _STOP.sub(" ", evolution._BRANCH.sub(" ", text.casefold()))
    words = {}
    for match in _TERM.finditer(clean):
        word = match[0]
        sizes = (len(word),) if word.isascii() else range(4, min(10, len(word)) + 1)
        for size in sizes:
            term = word[:size]
            if (term in evolution._GENERIC or evolution._GENERIC_CN.fullmatch(term)
                    or term in atlas.GENERIC or atlas.TERMS.fullmatch(term)):
                continue
            words.setdefault(term, match.start())
        if len(words) >= 48:
            break
    return words


_SUBJECTS = (
    ("产品测评", r"评测|测评|产品对比|产品规格"),
    ("排期", r"排期|里程碑|交付计划"),
    ("会议纪要", r"会议纪要|会议录音"),
    ("前端交互", r"前端|界面|交互设计"),
    ("内容选题", r"选题|文案|脚本创作"),
    ("工作流程", r"工作流|操作规范|操作流程"),
    ("知识管理", r"知识管理|长期记忆|记忆库"),
    ("智能助手", r"智能体|智能助手|\b(?:Codex|Hermes|Agent)\b"),
    ("电商", r"电商|店铺|商品详情"),
    ("手表", r"\bApple Watch\b"),
    ("耳机", r"\bAirPods\b"),
    ("平板", r"\biPad\b"),
)


def _label(term):
    # Never publish a free-form recurring span. Only render a meaningful,
    # recognized part of it. Opaque aliases are unusable as navigation.
    pieces = atlas.TERMS.findall(term)
    if len(pieces) >= 2 and "".join(pieces) == term:
        return "与".join(dict.fromkeys(pieces))
    suffix = _DETAIL.search(term)
    return suffix[0] if suffix else ""


def _project(card, plan, live):
    project = plan.get("project")
    if card["metadata"] or not project or project.get("state") != "linked":
        return ""
    name = unicodedata.normalize("NFKC", project["name"]).strip()
    if (not graph._name(name) or _private(name) or len(name) > 60
            or re.fullmatch(r"[A-Z][a-z]+ [A-Z][a-z]+", name)):
        return ""
    official = (card.get("record") or {}).get("topic") or card.get("topic")
    if official and graph._name(official) != graph._name(name):
        return ""
    supports = project.get("supports", [])
    if not official and supports and not any(uid in live and not live[uid]["metadata"]
                                             and uid != card["id"] for uid in supports):
        return ""
    for uid in supports:
        peer = live.get(uid)
        if not peer or _scope(peer) != _scope(card):
            return ""
    return name


def routes(cards, plans):
    """Return fresh paths, including empty lists for withdrawn or unclassified cards."""
    result = {uid: [] for uid in cards}
    live, fields, terms = {}, {}, {}
    # A repeated batch or the same evidence under a different heading
    # must not by itself establish a recurring topic.
    support = defaultdict(set)
    for uid, card in cards.items():
        plan = plans.get(uid)
        if (not plan or uid != card["id"] or not graph._valid(card)
                or card.get("locked") or card.get("conflict") or card.get("conflicts")
                or card.get("bucket") == "review" or "hold" in plan.get("steps", ())
                or plan.get("model") in ("declined", "conflict")
                or plan.get("metadata", card["metadata"]) != card["metadata"]):
            continue
        title = card["title"]
        body = "" if card["metadata"] else card["body"]
        text = unicodedata.normalize("NFKC", title + "\n" + body[:600])
        text = re.sub(r"(?<= )/(?= )", " ", text)
        if _private(text):
            continue
        live[uid], fields[uid] = card, text
        terms[uid] = _terms(text)
        event = card["event"]
        origin = event.get("batch") or event.get("source_event") or uid
        normalized = " ".join(unicodedata.normalize("NFKC", body or title).casefold().split())
        content = blake2s(normalized.encode(), digest_size=16).digest()
        for term in terms[uid]:
            key = (_scope(card), term)
            support[key, "origin"].add(origin)
            support[key, "content"].add(content)

    for uid, card in live.items():
        text, scope, plan = fields[uid], _scope(card), plans[uid]
        project = _project(card, plan, live)
        known = list(dict.fromkeys(atlas.TERMS.findall(text)))
        roles = [role for role, pattern in project_discovery.FACETS if re.search(pattern, text)]
        # Never consume plan labels derived from a hidden body.
        if not card["metadata"]:
            for label in plan.get("themes", ()):
                dest = roles if label in _ROLES else known
                if (label in _ROLES or atlas.TERMS.fullmatch(label)) and label not in dest:
                    dest.append(label)
        scores = {}
        for term, offset in terms[uid].items():
            key = (scope, term)
            count = min(len(support[key, "origin"]), len(support[key, "content"]))
            if count >= 2 and term != project.casefold():
                scores[term] = (-count, offset, -len(term), term)
        dynamic = []
        for term in sorted(scores, key=scores.get):
            if not any(term in w or w in term for w in dynamic):
                dynamic.append(term)
            if len(dynamic) == 2:
                break
        subjects = [name for name, pattern in _SUBJECTS if re.search(pattern, text, re.I)]
        subjects.extend(label for t in dynamic if (label := _label(t)))
        subjects.extend(t for t in known if t not in atlas.ACTIONS and t != project)
        subjects = list(dict.fromkeys(subjects))
        kind = _KIND.get(card.get("bucket")) or _KIND.get(card["kind"])
        details = [t for t in known if t in atlas.ACTIONS] + _DETAIL.findall(text) + roles
        if not subjects and project:
            subjects = roles or [t for t in known if t != project]
        paths = result[uid]

        def add(*parts):
            path = [s for s in parts if s]
            if len(path) >= 2 and path not in paths and len(paths) < 5:
                paths.append(path)

        for i, subject in enumerate(subjects[:3]):
            leaf = next((v for v in details if v != subject), kind)
            if project:
                add("项目", project, subject, leaf)
            if i == 0 and kind in ("实体", "经验", "偏好", "决策"):
                add(kind, subject, leaf if leaf != kind else "")
            add("专题", subject, leaf)
        if project and not subjects:
            add("项目", project, kind)
        if not paths and kind in ("实体", "经验", "偏好", "决策") and details:
            add(kind, details[0], next((v for v in roles if v != details[0]), ""))
    return result
