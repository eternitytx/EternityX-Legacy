"""Pure local directory labels for a pre-authorized managed_evidence.source.

No record writes, attribution, model calls or authorization decisions. Reasons
are fixed labels so the derived index never needs a copy of the source text.
"""
import re

import agent_routing
import automatic
import managed_evidence
import project_discovery
import review
from ranking import normalize

_REASONS = {
    "preference": "记录类型为偏好",
    "decision": "记录类型为决定",
    "experience": "记录类型为经验",
    "entity": "记录类型为实体",
    "event": "记录类型为事件",
    "fact": "记录类型为事实",
}
_UNCLEAR = re.compile(
    r"待核实|待核对|待确认|存在冲突|互相矛盾|说法不一|归属不明|尚不确定|无法确定|"
    r"不属于|无关项目|多个项目|跨项目|项目之间|仅作示例|[?？]"
)
_GENERIC = re.compile(r"项目|项目名|工程|工作|系统|平台|服务|版本|产品|需求|通用|临时|未命名|未知|示例|demo|test|project")
_CUES = {
    "preference": re.compile(r"^(?:我|本人)(?:一直|通常|一贯)?(?:偏好|习惯于|更喜欢|默认使用).+"),
    "decision": re.compile(r"^(?:我|本人|我们)?(?:已|最终)?决定(?:采用|改用|使用|保留|取消|停止|选择|启用|不再).+"),
    "experience": re.compile(r"^(?:复盘经验|经验教训|排障经验|经验总结)[：:].+"),
    "event": re.compile(r"^\d{4}[-年/]\d{1,2}[-月/]\d{1,2}日?.{0,50}(?:已完成|已举行|召开了|发生了|已发布).+"),
}


def _label(bucket, reason, topic=""):
    return {"bucket": bucket, "topic": topic, "reason": reason}


def _other_project(text, key):
    # Discovery may only have seen the beginning of an imported record.
    # Check every field, including the end of the body and the dossier receipt.
    if key:
        text = re.sub(r"项目名?\s*:\s*" + re.escape(key) + r"(?=$|[\s,。;！、])", "", text)
        text = text.replace("项目「" + key + "」", "").replace("项目《" + key + "》", "")
        text = text.replace(key if key.endswith("项目") else key + "项目", "")
    text = re.sub(r"(?:本|该|此|这个)项目", "", text)
    return bool(re.search(r"项目名?\s*[:「《]|[\w.-]{2,36}项目|项目[甲乙丙丁]|\bproject\s*:", text))


def classify(note):
    """Return exactly one reversible directory suggestion for this revision."""
    record = note.get("record") or {}
    title, body = note.get("title", ""), note.get("body", "")
    topic = (record.get("topic") or note.get("topic") or "").strip()
    key = normalize(topic)
    keys = {normalize(s) for s in (*note.get("project_keys", ()), note.get("topic"), topic) if s}
    text = normalize("\n".join((title, body, record.get("evidence", ""), record.get("branch", ""), topic)))
    if automatic._OVERRIDE.search(text) or agent_routing._DANGER.search(text):
        return _label("review", "内容含疑似操作指令，需核对")
    if not body.strip() or automatic._TENTATIVE.search(text) or _UNCLEAR.search(text):
        return _label("review", "缺少明确依据，需核对")
    if (note.get("conflict") or note.get("conflicts")
            or agent_routing._conflicts([note], {"findings": []})):
        return _label("review", "记录存在冲突或更正线索，需核对")
    # The managed source also recognizes directives with a literal project
    # subject even when background discovery has not indexed this revision.
    if not record and not note.get("explicit") and "项目" in text and len(keys) <= 1:
        subject = managed_evidence.filing_subject(dict(note, record=None, project_keys=sorted(keys),
                                                       client=note.get("client", "")))
        if subject:
            topic = key = subject
    else:
        subject = ""
    if len(keys) > 1 or _other_project(text, key):
        return _label("review", "项目范围不唯一，需核对")
    if managed_evidence.branch(dict(note, record={"branch": "", **record} if record else None)) is None:
        return _label("review", "分支范围不明确，需核对")
    if record or note.get("explicit") or subject:
        if (not key or (record and not record.get("topic")) or len(topic) > 80 or not topic.isprintable() or key.isdigit()
                or _GENERIC.fullmatch(key) or (not record and (
                    project_discovery.SKIP.fullmatch(key) or managed_evidence.ambiguous_subject(key)))):
            return _label("review", "项目名称不明确，需核对")
        return _label("project", "当前修订有正式项目档案" if record else "项目范围明确且唯一", topic)

    kind = note.get("kind")
    if kind not in _REASONS:
        return _label("review", "记录类型无法确定，需核对")
    if kind == "fact" and not review._CONDITION.search(body):
        cues = {bucket for bucket, pattern in _CUES.items() if pattern.match(body.strip())}
        if review.preference(body):
            cues.add("preference")
        if len(cues) == 1:
            return _label(cues.pop(), "正文有明确的类别表述")
        if cues:
            return _label("review", "记录类别不唯一，需核对")
    return _label(kind, _REASONS[kind])
