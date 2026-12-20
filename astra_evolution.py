"""Ephemeral private relations over one authorized, revision-checked snapshot.

The caller supplies live daily tasks after managed_learning._inputs. Acceptance
confirms the relation only. No edge changes a fact, rank, lifecycle or grant.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
import re
import unicodedata

import astra_facts
import astra_full
import curator_graph
import evolution
import project_evidence
import review


_LABELS = dict(change="历史变更", supplement="补充说明", duplicate="重复证据",
               conflict="未决冲突", progress="阶段变化", related="相关事项")
_DAILY = dict(conflict=("audit", "conflict"), duplicate=("relations", "duplicate"),
              timeline=("progress", "progress"), neighbor=("relations", "related"),
              daily_theme=("relations","related"), daily_project=("relations","related"),
              daily_evolution=("relations","change"), daily_supplement=("relations","supplement"),
              daily_conflict=("audit","conflict"), daily_duplicate=("relations","duplicate"),
              daily_progress=("progress","progress"))
_DATE = re.compile(r"(?<!\d)(\d{4})[-./年](\d{1,2})[-./月](\d{1,2})日?(?!\d)")
_PREFIX = re.compile(r"^[\s\[【（(]*(?:(?:更新|记录|修订|确认|决定|更正|生效)(?:时间|日期)?[于：: ]*)?$")
_UNSURE = re.compile(r"比如|假设|示例|草案|拟定|尚未|待定|未定|未知|不确定|取消|撤回|作废|无需|不要|不再|"
                     r"仅当|仅限|前提|条件|另有|否则|除外|例外|而非|并非|未曾|禁止修改|没有|失败|未生效")
_ADD = re.compile(r"补充|增补|追加|另加|另需|另须")
_EDIT = re.compile(r"更正|纠正|修订|改为|改用|调整为|更新为|变更为|切换为|更换为|换成")
_FROM = re.compile(r"(.{2,56}?)(?:从|由)([\w.+-]{1,36}?)(改为|调整为|切换为|变更为|更新为|换成)([\w.+-]{1,36})")
_VALUE = re.compile(
    r"([\w.-]{0,40}?(?:默认语言|格式|模板|字号|时区|端口|数据库|版本号?|状态|默认值|"
    r"部署位置|部署环境|存储位置|保留期限|保留天数|频率|周期|默认字体|开关))"
    r"(?:已|已经)?(?:是|为|:|=|设为|设置为|使用|采用|改用|改为|调整为|更新为|变更为|切换为|更换为|换成)"
    r"([\w.+-]{1,40})")
_SWITCH = re.compile(r"([\w.-]{2,40}?)(?:已|已经|设为|:)?(开启|关闭|启用|禁用|允许|禁止)")
_STAGES = (
    ("decided", "决策记录", re.compile(r"已(?:经)?决定|最终决定|我(?:们)?决定|决定(?:采用|使用|改用|选择)|确认采用")),
    ("implemented", "实现记录", project_evidence._OUTCOME["implemented"]),
    ("tested", "测试通过记录", project_evidence._OUTCOME["tested"]),
    ("released", "上线记录", re.compile(r"已(?:经)?(?:正式)?(?:上线|投产)(?!的|后|前)|已发布到生产环境|生产环境部署完成")),
    ("accepted", "验收记录", re.compile(r"验收(?:已)?通过|已通过验收|已完成验收")),
)


def _stage(text):
    """Describe the cited paragraph only. A project assignment proves no milestone."""
    if re.search("若|假如|如果|除非|一旦|举例|是否|只要|凡是|例如|[?？]", text):
        return ""
    stages = []
    for clause in re.split(r"[，,。；;！!\n]", text):
        if (project_evidence._UNCERTAIN.search(clause) or project_evidence._NEGATIVE.search(clause)
                or project_evidence._PENDING.search(clause) or _UNSURE.search(clause)
                or re.search("禁止|不得|不应|避免|之后|以后|预期|希望|要求|准备|如需|必须|应当|前提", clause)):
            continue
        if _EDIT.search(clause):
            stages.append("修订记录")
        if _ADD.search(clause):
            stages.append("补充说明")
        for key, label, pattern in _STAGES:
            if pattern.search(clause) and not project_evidence._milestone_denied(key, text, text):
                stages.append(label)
    return "、".join(dict.fromkeys(stages))


@dataclass(frozen=True)
class _Passage:
    uid: str
    revision: int
    event: str
    evidence: int
    origin: str
    project: str
    branch: str
    subject: str
    day: str
    basis: str
    text: str
    statement: str
    role: str
    period: str
    group: tuple
    compare: bool
    linked: str

    def ref(self):
        return dict(id=self.uid, revision=self.revision, evidence=self.evidence,
                    date=self.day, date_basis=self.basis)

    def timeline_ref(self):
        return dict(self.ref(), role=self.role, period=self.period, subject=self.subject,
                    stage=_stage(self.statement), date_label="资料日期" if self.basis == "source" else "原文日期")


def _date(text, source):
    """Distinguish a dated statement from a file date. Never use import time."""
    matches = list(_DATE.finditer(text))
    if len(matches) == 1 and _PREFIX.fullmatch(text[:matches[0].start()]):
        m = matches[0]
        try:
            day = date(*map(int, m.groups())).isoformat()
            return day, "quote", text[m.end():].lstrip(" ]】）),，:：\t")
        except ValueError:
            pass
    if isinstance(source, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", source):
        try:
            return date.fromisoformat(source).isoformat(), "source", text
        except ValueError:
            pass
    return "", "", text


def _passage(uid, card, plan):
    event, record = card["event"], card.get("record") or {}
    a = card.get("astra") or {}
    if (uid != card["id"] or not curator_graph._valid(card)
            or not event.get("project") or not event.get("owner")
            or event.get("source") in ("model", "assistant")
            or any(card.get(k) for k in ("locked", "metadata", "excluded"))
            or plan.get("metadata") or plan.get("model") == "declined"
            or a.get("isolated") or a.get("lifecycle") in ("expired", "core")
            or record.get("branch", card["branch"]) != card["branch"]):
        return
    n = a.get("evidence", 0)
    text = (a.get("quote") if a else card.get("body")) or ""
    if (not text.strip() or a and (type(n) is not int or n <= 0
            or a.get("id", uid) != uid or a.get("revision", card["revision"]) != card["revision"])):
        return
    stated = project_evidence.branch_of(dict(title=card.get("title", ""),
        body="\n".join((text, card.get("body", ""), record.get("evidence", "")))))
    if stated is None or stated and stated != card["branch"]:
        return
    p = plan.get("project") or {}
    linked = p.get("name") if p.get("state") == "linked" else ""
    name = linked or record.get("topic") or (card.get("topic") if card.get("explicit") else "") or ""
    keys = {v.casefold() for v in (name, record.get("topic"), card.get("topic"), *card.get("project_keys", ())) if v}
    if len(keys) > 1:
        return
    subject = a.get("subject", "")
    if not (2 <= len(subject) <= 16 and subject in text and subject.isprintable()):
        subject = ""
    text = unicodedata.normalize("NFKC", text).strip()
    day, basis, statement = _date(text, a.get("source_date"))
    role, period = a.get("role", ""), a.get("period", "")
    if role not in astra_full.ROLES:
        role = ""
    if period not in astra_full.TIMES:
        period = ""
    same = (name, card["branch"], a.get("domain"), a.get("applies"), subject)
    eligible = (bool(a) and not a.get("labels_only") and not card.get("conflict") and not card.get("conflicts")
                and card.get("bucket") != "review" and "hold" not in plan.get("steps", ())
                and plan.get("model") != "conflict" and p.get("state") != "candidate"
                and not (keys and not name) and not a.get("masked") and "〔" not in text
                and role != "待核实" and period not in ("需复核", "已废弃")
                and a.get("applies") != "适用范围待核实")
    compare = (eligible and not _UNSURE.search(text)
               and not project_evidence._UNCERTAIN.search(text) and not review._CONDITION.search(text))
    source = a.get("origin_id") or event.get("source_event")
    # A plan can describe a test still awaiting release. Preserve the dated
    # reference without treating the limitation as a new factual assertion.
    track = linked if eligible and source and not re.search("助手|转述|据称|假设|示例|网页建议", text) else ""
    origin = source or event.get("id") or uid
    return _Passage(uid, card["revision"], event.get("id", ""), n, origin, name, card["branch"], subject,
                    day, basis, text, statement, role, period, same, compare, track)


def _edge(a, b, kind, reason, *, directed=False, job="", state=""):
    status = "conflict" if kind == "conflict" else "confirmed" if state == "accepted" else "pending"
    return dict(source=a.ref(), target=b.ref(), kind=kind, status=status,
                label=_LABELS[kind], reason=reason, directed=directed, job=job, state=state,
                project=a.project if a.project == b.project else "", branch=a.branch,
                subject=a.subject if a.subject == b.subject else "")


def _refs(task):
    # Accept minimal live locators or the rendered, possibly multi-anchor review.
    refs = task.get("refs")
    if refs is None:
        refs = [ref for item in task.get("suggestions", ()) for ref in item.get("evidence", ())]
    return [dict(ref) for ref in refs]


def _review_pair(task, rows):
    pair = {}
    for ref in _refs(task):
        uid = ref.get("note") or ref.get("id")
        row = rows.get(uid)
        if (not row or type(ref.get("revision")) is not int or ref["revision"] != row.revision
                or ref.get("event", row.event) != row.event):
            return
        pair[uid] = row
    if len(pair) == 2:
        a, b = pair.values()
        if a.branch == b.branch and (not a.project or not b.project or a.project == b.project):
            return a, b


def _daily(rows, reviews):
    edges, declined = {}, set()
    for task in reviews:
        route, state = task.get("route"), task.get("state")
        if (task.get("provider", "astra") != "astra" or task.get("trigger", "daily") != "daily"
                or route not in _DAILY or not task.get("job")):
            continue
        work, kind = _DAILY[route]
        if task.get("task", work) != work:
            continue
        pair = _review_pair(task, rows)
        if not pair:
            continue
        a, b = pair
        key = frozenset((a.uid, b.uid))
        if state in ("rejected", "undone"):
            declined.add(key)
        elif state in ("pending", "accepted") and task.get("findings", True) not in ([], "[]", None):
            if key in edges and edges[key]["kind"] == "conflict" and kind != "conflict":
                continue  # Accepting another association cannot settle an outstanding conflict.
            # An input order may come from the migration, even on 'timeline'.
            directed = kind == "progress" and a.basis == b.basis == "quote" and a.day != b.day
            if directed and a.day > b.day:
                a, b = b, a
            reason = ("每日复核发现分歧，双方原文保留，尚未裁定" if kind == "conflict" else
                      "本人已采纳每日复核的关联，事实仍以原文为准" if state == "accepted" else
                      "每日复核提出关联，待本人核对")
            edges[key] = _edge(a, b, kind, reason, directed=directed, job=task["job"], state=state)
    for pair in declined:
        edges.pop(pair, None)
    return edges, {uid for pair in declined for uid in pair}


def _claim(row):
    """Compare one unqualified property, preserving identifiers and negation."""
    text = re.sub(r"^(?:更正|纠正|更新|修订)[:，, ]+", "", row.statement).strip().rstrip("。!")
    if not row.subject or len(text) > 120 or re.search(r"或|同时|以及|可能|尚|未|取消|不|暂|否认|并且|也可", text):
        return
    old = ""
    match = _FROM.fullmatch(text)
    if match:
        head, old, verb, value = match.groups()
        text = head + verb + value
    pref = review.preference(text)
    if pref:
        (name, prop), value = pref
        return name + prop, value, old
    match = _VALUE.fullmatch(text)
    if match and row.subject in match[1]:
        return match[1], match[2], old
    switch = _SWITCH.fullmatch(text)
    if switch and row.subject in switch[1]:
        name, mode = switch.groups()
        return (name, "许可" if mode in ("允许", "禁止") else "开关"), mode in ("允许", "开启", "启用"), old


def _transition(a, b, first, second):
    """A file timestamp cannot prove replacement. A preference need not match a fact."""
    if first[1] == second[1] or a.role != b.role and "纠正" not in (a.role, b.role):
        return
    for earlier, later, before, after in ((a, b, first, second), (b, a, second, first)):
        both = earlier.basis == later.basis == "quote"
        if both and earlier.day > later.day:
            continue
        if after[2] and after[2] == before[1]:
            return _edge(earlier, later, "change", "原文明确写出同一属性的旧值和新值", directed=True)
        if not after[2] and _EDIT.search(later.statement) and (
                both and earlier.day < later.day
                or earlier.period == "历史状态" and later.period == "持续有效"):
            return _edge(earlier, later, "change", "同一属性有明确变更措辞与先后依据", directed=True)
    if a.period == b.period == "持续有效" or a.basis == b.basis == "quote" and a.day == b.day:
        return _edge(a, b, "conflict", "同一属性出现不同取值，尚无明确替代依据")


def _supplement(a, b):
    if a.role != b.role:
        return
    for base, extra in ((a, b), (b, a)):
        if (not _ADD.search(extra.statement) or _EDIT.search(extra.statement)
                or re.search("不|未|禁止|勿|避免|暂缓|拒绝", extra.statement)):
            continue
        if base.basis == extra.basis == "quote" and base.day > extra.day:
            continue
        head = base.statement.rstrip("。")
        if extra.statement.startswith(head) and _ADD.match(extra.statement[len(head):].lstrip(" ,;")):
            return _edge(base, extra, "supplement", "原文保留同一表述并明确追加条件", directed=True)
        if base.group == extra.group and base.basis == extra.basis == "quote" and base.day < extra.day:
            return _edge(base, extra, "supplement", "同一主题的较晚原文明确列出补充内容", directed=True)


def _distinct(members, edges, *, copies=None):
    """One witness per origin and passage. Different wording labels can cite one passage."""
    seen, origins, distinct = {}, set(), []
    for row in sorted(members, key=lambda r: (r.day or "~", r.uid)):
        text = row.text.rstrip("。")
        if text in seen:
            base = seen[text]
            if (base.compare and row.compare and base.role == row.role
                    and base.group[2:4] == row.group[2:4] and (row.subject or len(text) >= 10)):
                if copies is not None:
                    copies.add(row.uid)
                if base.origin != row.origin:
                    edges.setdefault(frozenset((base.uid, row.uid)), _edge(
                        base, row, "duplicate", "两条修订的证据段相同，保留各自来源"))
            continue
        seen[text] = row
        if row.origin in origins or copies is None and not row.subject:
            continue
        origins.add(row.origin)
        distinct.append(row)
    return distinct


def _relations(distinct, edges, conflicts, project):
    # Subject labels can drift. Cross-subject comparisons in a linked project
    # still require the literal property and its applicability to match.
    previous = {}
    for row in distinct:
        claim = _claim(row) if row.compare else None
        if not claim:
            continue
        key = row.group[2:4], claim[0]
        if key in previous:
            other, prior = previous[key]
            pair = frozenset((other.uid, row.uid))
            if not project or other.group != row.group:
                edge = _transition(other, row, prior, claim)
                if edge:
                    if pair not in edges:
                        edges[pair] = edge
                    elif edge["kind"] == "conflict":
                        # Even an accepted association does not settle the two values.
                        conflicts.append(edge)
        previous[key] = row, claim
    for a, b in zip(distinct, distinct[1:]):
        if not a.compare or not b.compare or a.group[2:4] != b.group[2:4] or project and a.group == b.group:
            continue
        pair = frozenset((a.uid, b.uid))
        if pair not in edges and (edge := _supplement(a, b)):
            edges[pair] = edge


def _snapshot(cards, plans, reviews):
    rows = {}
    scopes = set()
    reviews = list(reviews)
    compared = {r.get("note") or r.get("id") for task in reviews for r in _refs(task)}
    for uid, card in cards.items():
        if not card.get("astra") and not card.get("learning") and uid not in compared:
            continue
        row = _passage(uid, card, plans.get(uid, {}))
        if row:
            scopes.add(curator_graph._scope(card)[:2])
            rows[uid] = row
    if len(scopes) != 1:
        return {}, {}, set()
    edges, declined = _daily(rows, reviews)
    return rows, edges, declined


def fact_candidates(cards, plans, *, reviews=()):
    """Suggest local evidence pairs only. The caller rechecks each grant before any dispatch."""
    rows, edges, declined = _snapshot(cards, plans, reviews)
    return astra_facts.project(rows, cards, plans, declined, edges, candidates=True)


def build(cards, plans, *, reviews=()):
    """Pure Studio projection. Supply only current private revisions, never whole histories."""
    rows, edges, blocked = _snapshot(cards, plans, reviews)
    facts = astra_facts.project(rows, cards, plans, blocked, edges)
    blocked.update(uid for pair, edge in edges.items() if edge["kind"] == "conflict" for uid in pair)
    groups, projects = defaultdict(list), defaultdict(list)
    for uid, row in rows.items():
        if uid in blocked:
            continue
        if row.compare:
            groups[row.group].append(row)
        if row.linked:
            projects[row.linked, row.branch].append(row)
    timelines, conflicts, copies, covered = [], [], set(), set()
    # Process cross-subject copies before assembling narrower subject histories.
    # Plans supply the project link, never hints, adjacent dates or a shared role.
    for (name, branch), members in projects.items():
        dated = [r for r in _distinct(members, edges, copies=copies) if r.day]
        if len(dated) < 3 or len({r.day for r in dated}) < 2:
            continue
        _relations(dated, edges, conflicts, True)
        covered.add(tuple(r.uid for r in dated))
        timelines.append(dict(kind="project", project=name, branch=branch, subject="",
                              refs=[r.timeline_ref() for r in dated]))
    for members in groups.values():
        distinct = _distinct((r for r in members if r.uid not in copies), edges)
        _relations(distinct, edges, conflicts, False)
        dated = [r for r in distinct if r.day]
        if (len({r.day for r in dated}) > 1 and tuple(r.uid for r in dated) not in covered
                and not evolution._GENERIC_CN.fullmatch(dated[0].subject)
                and dated[0].subject.casefold() not in evolution._GENERIC):
            row = dated[0]
            timelines.append(dict(kind="subject", project=row.project, branch=row.branch, subject=row.subject,
                                  refs=[r.timeline_ref() for r in dated]))
    return dict(facts=facts, edges=sorted([*edges.values(), *conflicts],
                                          key=lambda e: (e["kind"], e["source"]["id"], e["target"]["id"])),
                timelines=sorted(timelines, key=lambda t: (t["kind"], t["project"], t["branch"], t["subject"])))
