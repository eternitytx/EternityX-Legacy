"""Literal concept menus over authorized source cards. No plans or model output."""
from collections import defaultdict
from itertools import combinations
import re

from adapters.recall import learning
import agent_routing
import atlas
import brain_filing
import curator_filing
import evolution
from ranking import normalize


# Split on grammatical/operational boundaries, not a list of subject names.
_CUT = re.compile(
    r"我们|他们|关于|围绕|针对|有关|相关|分别|主要|最近|今天|明天|本次|本周|这次|目前|之后|之前|"
    r"如何|为什么|需要|应该|可以|建议|必须|希望|准备|继续|开始|尝试|考虑|允许|禁止|要求|"
    r"进行|开展|完成|结束|通过|使用|采用|支持|增加|新增|修改|更新|改为|改用|调整|整理|分析了|"
    r"发现|决定|确认|负责|提交|修复|优化|验证|复测|检查|测试了|记录了|学习了|尝试|研究了|采用了|利用|讨论|分享|讲解|"
    r"以及|并且|但是|因为|所以|然后|用于|依赖|涉及|来自|包含|已经|仍然|"
    r"[的了是与和及或在把对将从由为给按已需请我你他她它还要很更让再先后能被并而]")
_TAIL = re.compile(
    r"(?:项目|专题|任务|记录|笔记|说明|方案|报告|手册|指南|纪要|复盘|总结|资料|文档|"
    r"进展|进度|流程|问题|结果|方法|经验|实践|计划|案例|实验|参数|配置|步骤|数据|技巧|教程|测试)+$")
_FRAGMENT = re.compile(
    r"^(?:不|没|未|要|已|把|去|做|用|看|说|写|等|可|在|再|需|请|这|那|每|将|应|"
    r"比较|尝试|用于|如何|一个|一种|几个|当前|本次|最新|下次|下周|大家|自己|默认|重新|"
    r"继续|注意|不同|保持|添加|安排|提供|拿到|打开|关闭|执行|创建|生成|选择|导入|导出|保存)|"
    r"(?:成功|失败|正常|异常|不能|即可|一下|有效|稳定|之前|之后|时|中|上|下|到|过|出|完|来|去|着|吗|吧)$")
_PERSONAL = re.compile(
    r"(?i)人名|昵称|签名人|收件人|同学|老师|博士|经理|师傅|同事|工程师|教授|先生|女士|"
    r"主讲|对接人|参与者|经手人|负责人|撰稿|签字|序列号|设备号|设备编号|设备标识|机器码|编号[:：]|主机名|\b(?:serial|imei|uuid|device.id|s/n)\b|"
    r"(?<![A-Za-z])(?:[A-Z][a-z]+ ){1,2}[A-Z][a-z]+(?![A-Za-z])")
_HAN = re.compile(r"[\u3400-\u9fff]+")


def _visible(card):
    if (any(card.get(k) for k in brain_filing._BLOCK) or card.get("bucket") == "review"
            or card.get("decision") == "reject"):
        return None
    event = card.get("event") or {}
    if (event.get("source") in ("assistant", "model") or event.get("scope", "private") != "private"
            or event.get("status", "active") != "active"):
        return None
    title = card.get("title", "")
    body = "" if card.get("metadata") else card.get("body", "")
    text = title + "\n" + body
    clean = normalize(text)
    if (not clean or curator_filing._private(text) or curator_filing._private(clean)
            or agent_routing._DANGER.search(clean) or not learning.permitted_turn(text)
            or _PERSONAL.search(brain_filing._PRODUCT.sub(" ", text))
            or re.search(r"[A-Za-z]+[-_]?[0-9]{3,}|[0-9]{3,}[-_]?[A-Za-z]+", clean)):
        return None
    return title, body


def _concept(word):
    return (4 <= len(word) <= 12 and not _FRAGMENT.search(word)
            and not evolution._GENERIC_CN.fullmatch(word) and not atlas.PROCESS.search(word)
            and word not in atlas.GENERIC and word not in brain_filing._ACTIONS)


def _segments(text):
    for match in _HAN.finditer(text):
        for raw in _CUT.split(match[0]):
            word = _TAIL.sub("", raw)
            if len(word) >= 4:
                yield word


def _options(card, title, body):
    text = title + "\n" + body
    for part in (title, body):
        for word in _segments(part):
            if _concept(word):
                yield word
    # Existing inferred category labels are not evidence. Keep only literal
    # mentions, including recognizable product names but not arbitrary codes.
    for label in brain_filing.topics(card) if body else ():
        if label in text and (brain_filing._PRODUCT.fullmatch(label)
                              or _HAN.fullmatch(label) and (atlas.TERMS.fullmatch(label) or _concept(label))):
            yield label


def terms(card):
    """At most eight verbatim concepts, preferring headings and Chinese compounds."""
    visible = _visible(card)
    if not visible:
        return []
    title, body = visible
    words = list(dict.fromkeys(_options(card, title, body)))
    words.sort(key=lambda w: (not _HAN.fullmatch(w), w not in title, w not in body, len(w) > 8))
    return words[:8]


def _independent(a, b):
    left, right = a.get("event") or {}, b.get("event") or {}
    if not a.get("id") or not b.get("id") or a["id"] == b["id"]:
        return False
    if any(left.get(k) != right.get(k) for k in ("project", "owner")) or a.get("branch", "") != b.get("branch", ""):
        return False
    return not any(left.get(k) and left[k] == right.get(k) for k in ("id", "note", "batch", "source_event"))


def shared(cards, *, limit=8):
    """Find maximal common spans, including compounds embedded in unlike phrases."""
    index = defaultdict(dict)
    copies = {}
    for i, card in enumerate(cards):
        visible = _visible(card)
        if not visible:
            continue
        title, body = visible
        copies[i] = re.sub(r"[\W_]+", "", normalize(body.strip() or title))
        for word in _options(card, title, body):
            if len(word) >= 4:
                index[word][i] = True
        # A bounded prefix/suffix index can recover a concept even when
        # neither occurrence is a whole label. Never cut a code or a name.
        for phrase in _segments(title + "\n" + body):
            if len(phrase) > 24 or _FRAGMENT.search(phrase):
                continue
            # Never cut a recognized compound in half to invent an overlapping
            # category. Unknown compounds still qualify from whole text.
            inside = {j for match in atlas.TERMS.finditer(phrase)
                      for j in range(match.start()+1, match.end())}
            for size in range(4, min(len(phrase), 12) + 1):
                for start in (0, len(phrase)-size):
                    if start in inside or start+size in inside:
                        continue
                    word = phrase[start:start+size]
                    if _concept(word):
                        index[word].setdefault(i, False)

    ranked = []
    for word, hits in index.items():
        votes = set()
        for i, j in combinations(hits, 2):
            if copies[i] != copies[j] and _independent(cards[i], cards[j]):
                votes.update((i, j))
        if votes and (any(hits.values()) or len(votes) >= 3):
            ranked.append((word, votes, sum(hits[i] for i in votes)))
    ranked.sort(key=lambda r: (-len(r[1]), not _HAN.fullmatch(r[0]), -r[2], -len(r[0]), r[0]))
    result = []
    for word, votes, _ in ranked:
        if any(word in other and votes <= sources for other, sources in result):
            continue
        result.append((word, votes))
        if len(result) == limit:
            break
    return [word for word, _ in result]
