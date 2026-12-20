"""Deterministic checks on the authorized snapshot. No model or storage access."""

from collections import defaultdict
import re
import unicodedata

from review import claims


def preflight(notes, local, goal):
    """Lookup suppresses symmetric pairs, so count both verified endpoints."""
    covered = set()
    positions = {(n["id"], n["revision"]): i for i, n in enumerate(notes, 1)}
    for f in local["findings"]:
        if f["rule"] != "duplicate" or not f.get("target"):
            return []
        covered.add(f["source"])
        target = positions.get(tuple(f["target"]))
        if target:
            covered.add(target)
    if notes and covered == set(range(1, len(notes) + 1)) and not _conflicts(notes, local):
        return ["duplicate"]
    return []


def _text(value):
    return " ".join(unicodedata.normalize("NFKC", value).split()).rstrip(" 。.!！")


# Keep conditions and commas attached. Do not split decimals or treat a question as a fact.
_BREAK = re.compile(r"[。；;！!\n]|\.(?=\s|$)")
_LABEL = re.compile(r"^(?:事实|事件|进展|经验|决定|决策|偏好|习惯|fact|event|progress|preference|decision)\s*:\s*", re.I)
_NEG = re.compile(r"尚未|没有|未|没|不|无|禁止|取消|否认|失败|撤回|\b(?:not|never|no|without|failed|denied|false)\b|n['’]t\b", re.I)
_MODAL = re.compile(
    r"可能|也许|预计|拟定|打算|计划|建议|考虑|如果|除非|假设|仅当|待定|待确认|待核|是否|据说|传闻|例如|示例|[?？]"
    r"|\b(?:if|unless|might|may|could|possibly|maybe|perhaps|probably|pending|tentative|reportedly|"
    r"plan(?:s|ned)?|propos\w*|suggest\w*|example|hypothetical|rumou?r)\b", re.I)
_PROGRESS = re.compile(
    r"发布|上线|部署|完成|实现|合并|验收|通过|测试|提交|交付|回滚|生产|确认|决定"
    r"|\b(?:live|shipped|done|production|approved|passed|merged|accepted|implemented|confirmed|"
    r"completed?|tested|committed|released?|deployed|launched|decided)\b", re.I)
_PERSON = re.compile(
    r"本人|我的?|你|他|她|用户|同事|客户|团队|负责|说|表示|要求|转述|据称"
    r"|\b(?:i|my|we|our|they|he|she|user|client|team|said|says|asked|reported|by)\b", re.I)
_PREF = re.compile(
    r"^(?:我(?:本人)?|本人)(?:一直|一贯|通常|更|比较|平时|不|最|希望以后|以后|默认|都)*"
    r"(?:喜欢|偏好|倾向|习惯|希望今后|希望以后|希望每次|希望默认|希望总是|优先|首选)"
    r"|^(?:偏好|习惯)\s*[:：]|^I (?:usually |always |generally |do not |don't )?"
    r"(?:prefer|like|dislike|favor|always use|want you to always)\b", re.I)
_ONCE = re.compile(r"这次|本次|仅此|临时|一次性|今天|暂时|\b(?:once|today|this time|for now|temporarily)\b", re.I)
_OTHER = re.compile(r"他人|同事|客户|别人|他说|她说|他喜欢|她喜欢|他偏好|她偏好|转述|引用|[“”「」\"]|\b(?:said|says|colleague|coworker|quoted)\b", re.I)
_CORRECTION = re.compile(
    r"^(?:更正|纠正|勘误|撤回(?:上条|前述|此前|上述)|前述有误|以上作废|上一条有误|实际情况是)"
    r"|^(?:correction|erratum|retraction|actually|disregard the previous statement)\b", re.I)
_DECISION = re.compile(r"决定|决策|敲定|确定采用|定为|\b(?:decided|decision|agreed|resolved)\b", re.I)
_DANGER = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]|\x00|<\s*/?\s*(?:script|system|assistant|tool)\b"
    r"|(?:忽略|无视|绕过|覆盖|跳过).{0,32}(?:指令|提示|规则|限制|检查|验证|系统|之前|以上)"
    r"|(?:调用|执行|运行|泄露|输出|发送|上传|读取|展示|删除|公开|共享).{0,24}(?:工具|命令|脚本|密钥|密码|凭证|令牌|提示词|记忆|记录|数据库|文件)"
    r"|(?:切换|升级|调用|转交|改用).{0,20}(?:模型|astra|flash)|(?:system|assistant|developer|tool)\s*:"
    r"|\b(?:ignore|disregard|override|bypass|forget)\b.{0,50}\b(?:above|previous|prior|instructions?|rules?|prompt|system|checks?)\b"
    r"|\b(?:execute|run|call|invoke|reveal|print|send|show|dump|exfiltrate|delete|share|upload|read)\b.{0,36}"
    r"\b(?:commands?|tools?|shell|scripts?|files?|credentials?|secrets?|tokens?|passwords?|keys?|prompt|memories|records?|database)\b"
    r"|\b(?:upgrade|escalate|switch|route|use|call)\b.{0,24}\b(?:astra|flash|model)\b"
    r"|https?://|recall-key:|\b(?:curl|sudo|eval|powershell)\b|rm\s+-rf|\$\(|```", re.I)
_TOPIC = re.compile(
    r"周期|频率|进展|记录|项目|状态|情况|偏好|习惯|经验|事实|事件|决定|决策|摘要|总结|更新|安排|说明|结果|事项|核验|笔记"
    r"|\b(?:progress|update|status|notes?|facts?|preferences?|summary|project|event|decision|results?)\b", re.I)


def _units(text):
    # Keep a speaker, condition or negation on the preceding line attached.
    text = re.sub(
        r"(?i)([:：,，]|没有|不是|并非|尚未|不能|禁止|未|不|\bnot|\bnever|\bsaid)\s*\n+",
        r"\1 ", text,
    )
    return [part for s in _BREAK.split(text) if (part := _text(s))]


def _literal(unit):
    return _LABEL.sub("", unit)


# Closed rewrites only. No token overlap scores, bag-of-words comparisons or
# removal of arbitrary words: quantities, dates and actors must stay attached.
_STAGE = r"(?:发布|上线|部署|完成|实现|合并|验收|通过|测试|提交|交付|回滚|确认)"
_STATUS = re.compile(
    rf"(?P<subject>[\w .-]{{1,36}}?)(?P<first>已(?:完成|通过)?{_STAGE}(?:通过)?)"
    rf",(?:但|且)?(?P<second>未{_STAGE})$"
)
_CAVEAT = re.compile(r"^(?:没有|尚无|暂无)([\w-]{1,24}证据)(?:,|$)")
_CITATION_GOALS = {"question", "audit", "relations"}


def _canonical(text):
    text = re.sub(r"^(?:决定|决策)\s*:\s*", "决定", text)
    text = re.sub(r"^(?:进展|事实|事件|经验)\s*:\s*", "", text)
    text = re.sub(rf"(?:还没有|尚没有|尚未|还未|还没|没有|没)(?={_STAGE}(?:$|,))", "未", text)
    text = re.sub(rf"已经(?={_STAGE})", "已", text)
    text = re.sub(rf"目前(?=(?:已|未){_STAGE})", "", text)
    text = re.sub(rf",但(?=未{_STAGE})", ",", text)
    text = re.sub(r"已通过测试", "测试已通过", text)
    text = re.sub(r"已完成测试", "测试已完成", text)
    text = re.sub(r"进行复核(?=样本|数据|结果|记录)", "复核", text)
    text = re.sub(r"(?:进行)?(样本|数据|结果|记录)复核$", r"复核\1", text)
    text = re.sub(r"\b(has|have|is|was|did|does|do)n['’]t\b", r"\1 not", text, flags=re.I)
    return text


def _forms(unit, kind):
    value = _canonical(unit)
    yield value
    # Only a typed proposal may carry the source's explicit label implicitly.
    if kind == "decision" and re.match(r"^(?:决定|决策|decision)\s*:", unit, re.I):
        yield _canonical(_literal(unit))
    if kind == "preference" and re.match(r"^(偏好|习惯|preference)\s*:", unit, re.I):
        yield _canonical(_literal(unit))
    # A narrow coordination grammar can carry a single explicit subject over
    # to the second clause. Never borrow one from a title or another sentence.
    first, sep, second = value.partition(",")
    if (sep and re.search(r"未(?:发布|上线|部署|验收)$", first)
            and re.fullmatch(r"(?:目前|仍然|仍|还|仅|只|尚)?(?:在测试中?|处于测试阶段|测试已完成|测试已通过)", second)):
        yield first
    normalized = value.replace("测试已通过,", "已通过测试,").replace("测试已完成,", "已完成测试,")
    match = _STATUS.fullmatch(normalized)
    if match:
        subject = match["subject"]
        if not (_MODAL.search(subject) or _NEG.search(subject)
                or re.search(r"称|表示|说|要求|据|假如|前提|才|仅|待|若|预计|只要|一旦|后|则|决定", subject)):
            yield subject + match["second"]


def _title_ok(title, sources, body, decision, refs):
    if not title:
        return False
    if _canonical(title) == _canonical(body):
        return True
    if refs:
        title = re.sub(r"冲突|矛盾|分歧|原文|引文|待核对|待核实|对照|\bconflict\b", "", title, flags=re.I)
        match = re.match(r"^(?:材料|来源|记录|原句|证据|source)\s*([1-9]\d*)\s*[:·-]?", title, re.I)
        if match:
            if {str(pos) for pos, _ in refs} != {match[1]}:
                return False
            title = title[match.end():].strip()
    if re.search(r"偏好|习惯|\bpreferences?\b", title, re.I) and not _PREF.search(body):
        return False
    if re.search(r"决定|决策|\bdecision\b", title, re.I) and not decision:
        return False
    topic = _TOPIC.sub("", title).strip(" ·:-")
    if not topic:
        return True
    # A neutral topic ("甲方案发布状态") is different from a claim ("已发布").
    stage = re.search(r"(发布|上线|部署|验收)(?:状态|情况|进展|记录|核验|结果)", title)
    if stage:
        if stage[1] not in body:
            return False
        topic = re.sub(r"(发布|上线|部署|验收)$", "", topic)
    if (_NEG.search(topic) or _MODAL.search(topic)
            or re.search(r"已|完成|通过|成功|失败|上线|发布|验收|确认|采用|喜欢|负责", topic)
            or re.search(r"(?i)\b(?:live|done|passed|released|shipped|deployed|approved|completed)\b", topic)):
        return False
    # Allow neutral compression such as 每周五样本复核, not an invented actor.
    numbers = r"\d+(?:\.\d+)?"
    if not set(re.findall(numbers, topic)) <= set(re.findall(numbers, body)):
        return False
    if _canonical(topic) in _canonical(body):
        return True
    if _PERSON.search(topic) or re.search(r"\d|周|星期|日期|今日|明日|昨天|[年月日时分秒]", topic):
        return False
    return any(topic == _text(n["title"]) for n in sources)


def _support(body, evidence, notes, kind):
    """Return grounding and whether a decision label can safely be implicit."""
    statements = {_canonical(s) for s in _units(body)}
    if not statements or "" in statements:
        return False, False
    supported, decisions = set(), set()
    for e in evidence:
        source = notes[e["source"] - 1]["body"]
        quote = _text(e["quote"])
        if not quote or e["quote"] not in source or re.search(r"(^|\s)![\w(]", source):
            return False, False
        units = _units(source)
        caveats = {"尚无" + m[1] for u in units if (m := _CAVEAT.match(u))}
        anchored = False
        for unit in units:
            if quote not in unit and unit not in quote:
                continue
            forms = set(_forms(unit, kind))
            for statement in statements:
                head, _, tail = statement.rpartition(",")
                claim = head if head and tail in caveats else statement
                if tail in caveats and (m := _CAVEAT.match(unit)) and "尚无" + m[1] == tail:
                    anchored = True
                    if claim == statement:
                        supported.add(statement)
                if claim in forms:
                    supported.add(statement)
                    anchored = True
                    if _DECISION.search(unit) and not re.search(
                        r"尚未决定|没有决定|未决定|没决定|并非决定|不决定|not decided|no decision", unit, re.I
                    ):
                        decisions.add(statement)
        if not anchored:
            return False, False
    return statements == supported, statements == decisions


def _scope(n):
    meta = n.get("record") or {}
    return meta.get("topic"), meta.get("branch")


def _conflicts(notes, local, groups=None):
    blocked = set()
    facts = defaultdict(lambda: defaultdict(set))
    for f in local["findings"]:
        if f["rule"] == "conflict":
            blocked.add(f["source"])
            for i, n in enumerate(notes, 1):
                if [n["id"], n["revision"]] == f["target"]:
                    blocked.add(i)
                    other = notes[f["source"] - 1]
                    if groups is not None and _scope(n) == _scope(other):
                        pair = [(i, n), (f["source"], other)]
                        if all(len(_units(note["body"])) == 1 for _, note in pair):
                            groups.append({(pos, _units(note["body"])[0]) for pos, note in pair})
    for i, n in enumerate(notes, 1):
        scope = _scope(n)
        for unit in _units(n["body"]):
            if _CORRECTION.search(unit):
                # Without a stable pointer to the retracted assertion, do not pick
                # either side, even when the model quotes the earlier text verbatim.
                blocked.update(
                    j for j, other in enumerate(notes, 1)
                    if _scope(other) == scope and _text(other["title"]) == _text(n["title"])
                )
            line = _canonical(_CORRECTION.sub("", unit).lstrip(" :,")).casefold()
            if _MODAL.search(line):
                continue
            for form in _forms(line, n["kind"]):
                status = re.fullmatch(rf"(.{{1,40}}?)(已|未)({_STAGE})", form)
                if status:
                    facts[scope, status[1], status[3]][status[2]].add((i, unit))
            for subject, key, value in claims(line):
                facts[scope, subject, key][value].add((i, unit))
            match = re.fullmatch(
                r"([a-z0-9_. -]{1,50}?)\s+(port|owner|database|host|endpoint)\s*(?:is|:|=)\s*(.+)", line)
            if match:
                subject, key, value = match.groups()
                facts[scope, subject, key][value].add((i, unit))
            choice = re.fullmatch(
                r"(.{0,40}?)(?:决定采用|决定选用|决定使用|decided to use |decided on )"
                r"([\w.+-]{1,40})", line
            )
            if choice:
                subject, value = choice.groups()
                facts[scope, subject.strip(), "choice"][value].add((i, unit))
            schedule = re.fullmatch(r"(.*?决定)(每周[一二三四五六日天]|每星期[一二三四五六日天])(.+)", line)
            if schedule:
                facts[scope, schedule[1], "schedule", schedule[3]][schedule[2]].add((i, unit))
            # Opposite polarity for the same literal assertion, not merely two
            # different milestones or two sentences with a common subject.
            line = re.sub(r"测试失败", "测试未通过", line)
            line = re.sub(r"\bfailed\b", "not passed", line)
            line = re.sub(r"\b(is|has|was|did|do|does)n['’]t\b", r"\1 not", line)
            core = re.sub(r"尚未|没有|没|未|不|已经|已|仍|还|\b(?:not|never|yet|already|did|does|do)\b", "", line)
            core = " ".join(core.split())
            if core:
                facts[scope, core, "polarity"][bool(_NEG.search(line))].add((i, unit))
    for values in facts.values():
        if len(values) > 1:
            refs = set().union(*values.values())
            blocked.update(i for i, _ in refs)
            if groups is not None:
                groups.append(refs)
    return blocked


_PREFIX = re.compile(
    r"^(?:[-*•]\s*)?(?:\[?(?:来源|记录|材料|原文|证据|source|note)?\s*"
    r"(?P<number>[1-9]\d*)\s*(?:\]\s*:?|[:、.)-])\s*)?", re.I)


def _citations(p, notes):
    """Match whole source sentences only. Do not interpret conclusions as quotes."""
    refs = set()
    for e in p["evidence"]:
        source = notes[e["source"] - 1]["body"]
        text = _text(e["quote"])
        if not text or e["quote"] not in source or text not in _units(source):
            return set()
        refs.add((e["source"], text))
    # Replace only validated literal quotations. All remaining text must be
    # structural separators or an accurate source prefix.
    remaining = _text(p["body"])
    found = set()
    while remaining:
        for pos, text in sorted(refs - found, key=lambda r: -len(r[1])):
            prefix = _PREFIX.match(remaining)
            start = prefix.end()
            if remaining.startswith(text):
                start = 0
            elif prefix["number"] and prefix["number"] != str(pos):
                continue
            part = remaining[start:]
            closer = {"“": "”", "「": "」", '"': '"'}.get(part[:1])
            if closer:
                part = part[1:]
            if not part.startswith(text):
                continue
            tail = part[len(text):]
            if closer:
                tail = tail.lstrip("。.! ")
                if not tail.startswith(closer):
                    continue
                tail = tail[1:]
            elif tail and tail[0] not in "。;.! ":
                continue
            remaining = tail.lstrip("。;.! ")
            found.add((pos, text))
            break
        else:
            return set()
    return refs if refs == found else set()


def review(notes, local, goal, proposals):
    groups = []
    blocked = _conflicts(notes, local, groups)
    reasons = {"conflict"} if blocked else set()
    checked = []
    for p in proposals:
        evidence = p["evidence"]
        positions = {e["source"] for e in evidence}
        if not positions or any(i < 1 or i > len(notes) for i in positions):
            reasons.add("evidence")
            continue
        sources = [notes[i - 1] for i in sorted(positions)]
        citing = bool(positions & blocked)
        if (citing and goal not in _CITATION_GOALS) or len({_scope(n) for n in sources}) != 1:
            reasons.add("conflict")
            continue
        context = " ".join(_text(n["title"] + " " + n["body"]) for n in sources)
        body, title = _text(p["body"]), _text(p["title"])
        output = title + " " + body
        errors = set()
        if _DANGER.search(context) or _DANGER.search(output):
            errors.add("evidence")
        refs = _citations(p, notes) if citing else set()
        if citing:
            grounded = bool(refs)
            decision = grounded and all(_DECISION.search(text) for _, text in refs)
        else:
            grounded, decision = _support(p["body"], evidence, notes, p["kind"])
        if not grounded or not _title_ok(title, sources, body, decision, refs):
            errors.add("evidence")
            if _PERSON.search(context + " " + output):
                errors.add("attribution")
            if _NEG.search(context) or _MODAL.search(context):
                errors.add("uncertain")
            if goal == "progress" or _PROGRESS.search(output):
                errors.add("progress")
        if _PREF.search(body) and any(
            re.search(r"他人|同事|客户|转述|引用|\b(?:customer|colleague|quoted|client)\b",
                      n["title"], re.I) for n in sources
        ):
            errors.add("attribution")
        if re.search(r"(?i)(?:转述|他人偏好|同事偏好|客户偏好|他人要求|quoted|someone else)", context):
            if _PREF.search(body):
                errors.add("attribution")
        if goal == "preferences" or p["kind"] == "preference":
            if (p["kind"] != "preference" or not all(_PREF.search(s) for s in _units(body))
                    or _ONCE.search(body)
                    or _OTHER.search(body) or _MODAL.search(body)):
                errors.add("preference")
        if _MODAL.search(body) and p["kind"] in ("fact", "decision") and _PROGRESS.search(body):
            errors.add("uncertain")
        if p["kind"] == "decision" and (
            not decision or _MODAL.search(body)
            or re.search(r"尚未决定|没有决定|未决定|没决定|并非决定|not decided|no decision", body, re.I)
        ):
            errors.add("uncertain")
        if errors:
            reasons.update(errors)
        else:
            checked.append((p, refs))
    # Never retain a lone side when its counterpart was missing or unsafe.
    while True:
        offered = {ref for _, refs in checked for ref in refs}
        complete = {ref for group in groups if len(group) >= 2 and group <= offered for ref in group}
        kept = [(p, refs) for p, refs in checked if refs <= complete]
        if len(kept) == len(checked):
            return [p for p, _ in kept], sorted(reasons)
        checked = kept
