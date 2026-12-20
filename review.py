"""Conservative candidate review for explicit changes, without model calls or auto-sharing."""

from collections import defaultdict
import json
import re
import unicodedata

import dossier
from sharing import pending_reason

SCHEMA = """
CREATE TABLE IF NOT EXISTS review_receipts(
    receipt TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('accept','keep','replace')),
    candidate TEXT NOT NULL, candidate_revision INTEGER NOT NULL,
    target TEXT, target_revision INTEGER
);
CREATE INDEX IF NOT EXISTS review_owner ON review_receipts(project,owner);
CREATE INDEX IF NOT EXISTS review_candidate ON review_receipts(candidate);
CREATE INDEX IF NOT EXISTS review_target ON review_receipts(target);
CREATE TRIGGER IF NOT EXISTS expire_review AFTER INSERT ON revisions
BEGIN
    DELETE FROM review_receipts WHERE candidate=NEW.note OR target=NEW.note;
END;
"""

# Compare explicit values or opposite assertions about the same subject and property.
# Unknown syntax is not evidence of agreement, and never edits an existing fact.
PROPERTY = re.compile(
    r"(?P<subject>[\w.-]{1,50}?)(?:目前|现在|以后|统一|已经|已|默认|将|仍|正式)*"
    r"(?P<property>部署(?:位置|地址|目标|环境)?|运行|放|存放|保存|存储|数据库|端口|负责人)"
    r"(?:目前|现在|已经|已|统一|默认|将|正式)*"
    r"(?:改为|改到|改用|迁至|换成|设为|设置为|是|为|到|在|于|使用|[:=])"
    r"(?P<value>[\w.:/-]{1,80})$"
)
ALIASES = {"运行": "部署", "保存": "存储", "放": "存储", "存放": "存储"}


_PILOT = r"(?:试运行|试点|试跑|试用|预演|联调)"
_ENTITY = r"([\w.-]{1,35}?(?:项目|服务|系统|应用|平台))"
_PLACE = r"([\w.-]{1,40})"
_TRIAL_AT = re.compile(_ENTITY + r"的?(" + _PILOT + r")(?:位置|地点)?(为|是|:|改在|改到|调整到|不是|不在)" + _PLACE)
_TRIAL_PLAN = re.compile(_ENTITY + r"(?:已决定|决定|确认)?(?:先)?(在|不在|不再在)" + _PLACE + "(" + _PILOT + ")")
_STATUS = re.compile(_ENTITY + r"(已|已经|尚未|未|还没|没有)(上线|发布|实现|验收|通过测试|通过验收)")
_CONDITION = re.compile(
    r"如果|除非|假如|据说|据称|可能|建议|考虑|计划|预计|暂定|是否|待确认|待核对|"
    r"推测|猜测|助手|转述|网页|假设|[?？]|通过后|才在|之前|曾经|原先|待核实|未确认|未经核实|未证实|未验证"
)
_LANGUAGE = r"(简体中文|繁体中文|中文|英文|英语|日文|日语|韩语|德语|法语|西班牙语)"
_DOCUMENT = r"(日报|周报|月报|季报|年报|简报|汇报|报告|会议纪要|摘要|总结|说明书|文案|邮件|公告)"
_DEFAULT = re.compile(
    r"(?:以后|今后|往后)?(?:我的?)?默认(?:用|使用|采用)" + _LANGUAGE + r"(?:来)?(?:输出|撰写|编写|写|生成)" + _DOCUMENT)
_LANGUAGE_VALUE = re.compile(
    _DOCUMENT + r"的?默认(?:语言(?:为|是|:|改为)|用|使用|采用)" + _LANGUAGE + r"(?:来)?(?:输出|撰写|编写|写|生成)?")


def preference(body):
    """The whole preference must identify one scope and one value."""
    statement = re.sub(r"\s+", "", unicodedata.normalize("NFKC", body)).rstrip("。!")
    matched = _DEFAULT.fullmatch(statement)
    if matched:
        return (matched[2], "默认语言"), matched[1]
    matched = _LANGUAGE_VALUE.fullmatch(statement)
    if matched:
        return (matched[1], "默认语言"), matched[2]
    return None


def _milestones(statement):
    text = re.sub(r"^(?:我(?:们)?(?:已|已经)?(?:确认|决定)|本人确认|已决定|更正)[:：]?", "", statement)
    status = _STATUS.fullmatch(text)
    if status:
        subject, truth, action = status.groups()
        key = {"上线": "上线", "发布": "上线", "实现": "实现", "通过测试": "测试",
               "通过验收": "验收", "验收": "验收"}[action]
        return {(subject, key + "状态", truth in ("已", "已经"))}
    trial = _TRIAL_AT.fullmatch(text)
    plan = _TRIAL_PLAN.fullmatch(text)
    if trial:
        subject, phase, op, target = trial.groups()
    elif plan:
        subject, op, target, phase = plan.groups()
    else:
        return set()
    if re.search(r"或者|同时|并且|或|以及|取消|作废|撤回|条件|前提", target):
        return set()
    affirmative = op not in ("不是", "不在", "不再在")
    # Denying one target contradicts that exact target, never a different one.
    result = {((subject, target), phase + "目标", affirmative)}
    if affirmative:
        result.add((subject, phase + "位置", target))
    return result


def claims(body):
    result = set()
    if _CONDITION.search(body):
        return result
    for clause in re.split(r"[。！？，；\n,;!?]", unicodedata.normalize("NFKC", body).casefold()):
        statement = re.sub(r"\s+", "", clause)
        result.update(_milestones(statement))
        if re.search("是否|不再|不要|可能|建议|计划|尚未|取消|考虑|如果|暂不|不用|禁止", statement):
            continue
        # A service moving to another host is also a deployment change.
        statement = re.sub(
            r"^([\w.-]{1,35}?服务|服务)(?:已)?(?:改到|迁至)(.+主机)$", r"\1部署在\2", statement
        )
        match = PROPERTY.fullmatch(statement)
        if match:
            subject, prop, value = match.groups()
            key = "部署" if prop.startswith("部署") else ALIASES.get(prop, prop)
            result.add((subject, key, value.rstrip(".")))
    return result


def normalized(body):
    return " ".join(unicodedata.normalize("NFKC", body).casefold().split())


def assertions(body, kind, stage):
    if kind == "preference":
        pref = preference(body)
        return {(*pref[0], pref[1])} if pref and stage == "unknown" else set()
    if stage == "proposed" or (kind not in ("fact", "decision") and stage != "decided"):
        return set()
    return claims(body)


class ReviewIndex:
    """Shortlist one private group within a single read transaction.

    Use only necessary conditions for each rule. The authoritative comparison
    still runs in preview, in the exact order returned by dossier.rows.
    """

    def __init__(self, rows):
        self.rows = rows
        self.bodies = defaultdict(list)
        self.titles = defaultdict(list)
        self.properties = defaultdict(list)
        for i, row in enumerate(rows):
            stage = json.loads(row["payload"])["stage"]
            self.bodies[stage, normalized(row["body"])].append(i)
            self.titles[stage, row["title"]].append(i)
            for subject, prop, _ in assertions(row["body"], row["kind"], stage):
                self.properties[subject, prop].append(i)

    def candidates(self, note, stage):
        selected = set(self.bodies.get((stage, normalized(note["body"])), ()))
        selected.update(self.titles.get((stage, note["title"]), ()))
        for subject, prop, _ in assertions(note["body"], note["kind"], stage):
            selected.update(self.properties.get((subject, prop), ()))
        return (self.rows[i] for i in sorted(selected))


def preview(db, actor, title, body, kind, meta, status, existing=None, *, active=None):
    """Compare only current private revisions. Never persist references or infer approval."""
    matches = []
    result = dict(
        scope="private", suggested="private", status=status, rule="dossier",
        reason="项目档案保留在个人空间。", matches=matches,
    )
    if existing is not None:
        result.update(rule="replay", status=existing["status"], reason="事件已处理，沿用当前记录。")
        if existing["status"] == "active":
            return result

    text = normalized(body)
    incoming = assertions(body, kind, meta["stage"])
    if active is None:
        active = dossier.rows(db, actor, True, group=(meta["topic"], meta["branch"]))
    for row in active:
        old = json.loads(row["payload"])
        if (old["topic"], old["branch"]) != (meta["topic"], meta["branch"]):
            continue
        ref = dict(id=row["id"], revision=row["revision"])
        same_stage = old["stage"] == meta["stage"]
        if same_stage and text == normalized(row["body"]):
            matches.append(dict(ref, rule="duplicate", reason="同阶段正文规范化后完全相同。"))
            continue
        changes = set()
        if incoming:
            for subject, prop, value in assertions(row["body"], row["kind"], old["stage"]):
                if any((subject, prop) == (a, b) and value != c for a, b, c in incoming):
                    changes.add(prop)
        if changes:
            matches.append(dict(ref, rule="property_conflict",
                                reason="同一对象的" + "、".join(sorted(changes)) + "属性值不同。"))
        elif same_stage and title == row["title"]:
            matches.append(dict(ref, rule="title_conflict", reason="同阶段标题相同，正文不同。"))

    hold = pending_reason(title, body, kind, meta) if actor["access"] == "write" else None
    if hold and existing is None and not matches:
        result.update(rule="restricted", reason=hold, status="draft")
    if matches and existing is None:
        conflict = any(item["rule"] != "duplicate" for item in matches)
        result.update(
            rule="conflict" if conflict else "duplicate",
            reason="与生效记录冲突，需私人复核。" if conflict else "正文重复，需私人复核。",
            status="draft",
        )
    return result
