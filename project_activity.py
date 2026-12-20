"""Extract contiguous project excerpts. Only an explicit, later, same-task
closure may retire work. The original revision remains in the changes feed.
"""
from datetime import datetime
import re

import project_evidence as evidence

_LABEL = {
    "blockers": r"阻塞项?|阻碍|受阻|卡在|卡点|失败|缺少|尚缺|无法|风险",
    "todos": r"待办事项|待办|下一步|计划|准备|仍需|还需|待处理|待完成|TODO",
}
_OPEN = {k: re.compile(v, re.I) for k, v in _LABEL.items()}
_CLOSED = {
    "blockers": re.compile(r"(?:已(?:经)?|现已)(?:解决|解除|消除|排除|恢复|修复|清除)|不再阻塞"),
    "todos": re.compile(r"已(?:经)?(?:完成|办结|处理完|做完)|完成了|已取消"),
}
_DONE = re.compile(r"已(?:经)?(?:完成|实现|修复|解决|解除|合并|提交|交付|通过|部署|更新)|"
                   r"(?:回归|测试|验收)(?:已)?通过|完成了|提交成功|构建成功")
_HISTORY = re.compile(r"历史|曾经|此前|过去|之前|原先|回顾|以往")
_CONDITION = re.compile(r"如果|假设|假如|一旦|除非|倘若|是否|可能|预计|建议|计划中|[?？]|完成后|通过后")
_GOAL = re.compile(r"目标|目的|旨在|要解决")
_ENV = re.compile(r"环境|主机|部署|运行在|设备|服务器|仓库|架构|依赖|拥有|地址")
_NO_OPEN = re.compile(r"无(?:当前)?(?:阻塞|待办|风险)|没有(?:阻塞|待办|风险)|无须|无需|不再需要|已撤销|已取消")
_PARTS = re.compile(r"[^，,。；;！!\n]+(?:[，,]\s*(?:现已|已(?:经)?)(?:解决|解除|完成|办结|修复)(?=[。；;！!\n]|$))?[。；;！!]?")
_STAGE = {"implemented": "实现|开发", "tested": "回归|测试", "released": "上线|投产|发布",
          "accepted": "验收", "decided": "决定|确认|敲定"}


def mixed(text):
    return bool(_OPEN["todos"].search(text) or _CONDITION.search(text))


def _time(meta):
    # Host learning receipts may arrive in a different order from occurrence.
    if meta["source"] in ("writer", "studio"):
        try:
            stamp = datetime.fromisoformat(meta["updated"])
            if stamp.tzinfo:
                return stamp.timestamp()
        except (TypeError, ValueError, OverflowError):
            pass
    return meta["occurred"] or 0


def _subject(text, field):
    # Strip only boundary labels, never guess identity from overlapping words.
    label = "阻塞项?|卡点|风险" if field == "blockers" else _LABEL[field]
    text = text.strip(" ，,。；;！!：:")
    text = re.sub(r"^(?:当前|本次)?(?:" + label + r")[：: ]*", "", text, flags=re.I)
    text = re.sub(r"(?:的)?(?:" + label + r")$", "", text, flags=re.I).strip(" ：:")
    if 2 <= len(text) <= 80 and not re.search(r"所有|全部|本项目|该项目|各项", text):
        if text not in ("问题", "项目", "任务", "事项", "工作", "工程", "联调", "测试", "回归"):
            return text
    return ""


def _closure(text):
    for field, marker in _CLOSED.items():
        match = marker.search(text)
        if not match:
            continue
        left = _subject(text[:match.start()], field)
        right = _subject(text[match.end():], field)
        if bool(left) != bool(right):
            yield field, left or right


def excerpts(records, topic):
    """Yield (row id, field, text) after comparing the entire eligible snapshot."""
    closed, candidates = {}, []
    for row, meta in records:
        when = _time(meta)
        stage = meta["stage"]
        body = row["body"]
        parts = [m.group().strip() for m in _PARTS.finditer(body) if m.group().strip()]
        historical = _HISTORY.search(row["title"])
        for part in parts:
            if historical or len(part) > 240 or _HISTORY.search(part):
                continue
            conditional = _CONDITION.search(part)
            planned = _OPEN["todos"].search(part)
            negative = evidence._NEGATIVE.search(part)
            done = (_DONE.search(part) and not negative and not conditional
                    and not evidence._UNCERTAIN.search(part) and stage != "proposed")
            if (not conditional and not negative and stage != "proposed"
                    and not evidence._UNCERTAIN.search(part)):
                for key in _closure(part):
                    if key[1] not in (topic, topic + "项目"):
                        closed[key] = max(when, closed.get(key, 0))
            if _GOAL.search(part):
                yield row["id"], "goal", part
            if _ENV.search(part) and not planned and not conditional and not negative:
                yield row["id"], "environment", part
            if stage == "unknown" and done and not planned:
                yield row["id"], "progress", part
            if _NO_OPEN.search(part) or conditional:
                continue
            for field, marker in _OPEN.items():
                if not marker.search(part) and not (field == "todos" and stage == "proposed"):
                    continue
                if _CLOSED[field].search(part) and not negative:
                    continue
                if field == "blockers" and planned:
                    continue
                candidates.append((row["id"], field, part, when))
        if stage in _STAGE and not historical:
            field = "decisions" if stage == "decided" else "progress"
            if len(body) <= 240 and not mixed(body):
                yield row["id"], field, body
            else:
                for part in parts:
                    if (len(part) <= 240 and re.search(_STAGE[stage], part)
                            and not _OPEN["todos"].search(part) and not _CONDITION.search(part)
                            and not evidence.denied(stage, part)):
                        yield row["id"], field, part
    for uid, field, text, when in candidates:
        if not when or closed.get((field, _subject(text, field)), 0) <= when:
            yield uid, field, text
