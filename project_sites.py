"""Owner-scoped relationship clues from complete, named placement assertions.

These addresses identify a projection, never an editable entity. No external
lookup, graph traversal, or inference from title similarity or previous text.
"""
from collections import defaultdict
from hashlib import sha256
import json
import re

import evolution
import project_evidence as evidence

_NAME = r"[\w.-]{1,36}?"
_SUBJECT = rf"(?P<subject>{_NAME}(?:项目|服务|系统|平台|应用))"
_TARGET = r"(?P<target>[\w.-]{2,40})"
_DEVICE = re.compile(r"[\w.-]+(?:机|服务器|工作站|终端|设备|节点|集群|电脑)|(?:host|node|srv)-[a-z0-9-]*\d+", re.I)
_SERVICE = re.compile(r"[\w.-]+(?:服务|平台|系统|应用)")
_PILOT = r"(?:试运行|试点|试跑|预演|联调)"
_RULES = (
    ("pilot", re.compile(_SUBJECT + r"的?" + _PILOT + r"(?:位置|地点)?(?:为|是|：|:|改在|改到|调整到)" + _TARGET)),
    ("pilot", re.compile(_SUBJECT + r"(?:已决定|决定|确认)?(?:先)?在" + _TARGET + _PILOT)),
    ("planned_on", re.compile(_SUBJECT + r"(?:计划|拟|准备)部署(?:在|于|到)" + _TARGET)),
    ("deployed_on", re.compile(_SUBJECT + r"(?:已经|已)部署(?:在|于|到)" + _TARGET)),
    ("supersedes", re.compile(_SUBJECT + r"已(?:取代|替代)" + _TARGET)),
)
_AMBIGUOUS = re.compile(r"或者?|以及|同时|其中|之一|待定|未知|未定|其他|一台|某台|备用|暂定|不详|任意|原来|"
                        r"曾经|原先|先前|历史|先后|以前|之前|不确定|备选|对比|多台|示例|可能|也许|疑似|"
                        r"(?:机|服务|项目|系统|平台|节点|设备|服务器)[与和及]|^(?:该|本|此|某|这个|那个|新旧)")
_PREFIX = re.compile(r"^(?:我(?:们)?(?:已)?(?:确认|决定)|本人确认|已决定|更正)[：:]?")
_DENY = re.compile(r"不在|不再|并未|尚未|没有|不是|未部署|撤回|作废|取消|已下线|已停用|已迁离|不属实|否认|失败")


def _kind(name):
    if _AMBIGUOUS.search(name) or name.startswith((".", "-", "我", "他", "她")) or "的" in name or ".." in name:
        return None
    if _DEVICE.fullmatch(name):
        return "device"
    if _SERVICE.fullmatch(name):
        return "service"
    return None


def _assertion(row, meta, topic):
    quote = row["body"].strip()
    if len(quote) > 160 or row["kind"] in ("preference", "entity"):
        return
    text = _PREFIX.sub("", quote.removesuffix("。").removesuffix("."))
    context = "\n".join((_PREFIX.sub("", row["title"]), text, _PREFIX.sub("", meta["evidence"])))
    if (evolution._ATTRIBUTION.search(context) or evidence._NEGATIVE.search(context)
            or _DENY.search(context) or _AMBIGUOUS.search(context)):
        return
    for kind, rule in _RULES:
        match = rule.fullmatch(text)
        if not match:
            continue
        subject, name = match.groups()
        category = _kind(name)
        if (not category or subject == name or _AMBIGUOUS.search(subject)
                or subject.endswith("项目") and subject not in (topic, topic + "项目")):
            return
        if kind == "planned_on":
            context = re.sub(r"(?:计划|拟|准备)部署|部署计划", "部署", context)
        elif meta["stage"] == "proposed":
            return
        if evidence._UNCERTAIN.search(context) or evidence._PENDING.search(context):
            return
        return subject, kind, category, name, quote


def project(who, topic, branch, records, local, entities, formal):
    """Never pick a winner among competing current targets. A corrected
    revision replaces its prior receipt before reaching this function."""
    candidates = defaultdict(dict)
    denied = set()
    for row, _ in [*records, *formal]:
        body = row["body"]
        if not _DENY.search(body):
            continue
        match = re.match(_SUBJECT, _PREFIX.sub("", body))
        if match:
            if re.search(_PILOT, body):
                denied.add((match["subject"], "pilot"))
            if "部署" in body:
                denied.update((match["subject"], k) for k in ("planned_on", "deployed_on"))
    for row, meta in records:
        parsed = _assertion(row, meta, topic)
        if not parsed:
            continue
        subject, kind, category, name, quote = parsed
        # A text clue cannot bypass a missing, ambiguous or renamed reference.
        targets = [local.get(uid) or entities.get(uid) for uid in json.loads(row["related"])]
        if targets:
            if any(t is None for t in targets):
                continue
            names = [t["title"] for t in targets if t["kind"] == "entity"]
            if names and (names.count(name) != 1 or names.count(subject) > 1):
                continue
        candidates[subject, kind].setdefault((category, name), dict(
            subject=subject, kind=kind, note=row["id"], revision=row["revision"],
            occurred=meta["occurred"] or None, branch=branch, evidence=quote))
    sites = {}
    for key, targets in candidates.items():
        if key in denied or len(targets) != 1:
            continue
        (category, name), link = next(iter(targets.items()))
        uid = sha256(json.dumps([who, topic, branch, category, name]).encode()).hexdigest()
        if uid not in sites and len(sites) >= 24:
            continue
        site = sites.setdefault(uid, dict(id=uid, name=name, kind=category, links=[]))
        if len(site["links"]) < 24:
            site["links"].append(link)
    return list(sites.values())
