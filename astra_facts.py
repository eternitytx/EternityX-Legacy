"""Read-only fact histories over live, owner-scoped passages.

Values exist only while comparing evidence. No inferred claim, article,
receipt or membership in this view grants permission to edit or send a note.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import re
from typing import TYPE_CHECKING

import agent_routing
import agent_tools
import astra_full
import evolution
import managed_evidence
import project_evidence
import review

if TYPE_CHECKING:
    from astra_evolution import _Passage


# A subject label alone is not an attribute. Keep qualified properties separate
# (default format vs format, trial vs production, storage vs deployment).
_FIELD = (r"默认语言|回复长度|回复格式|回复顺序|默认格式|归档格式|格式|默认模板|模板|字号|"
          r"默认时区|时区|端口|数据库|版本号?|状态|默认值|默认字体|默认设备|默认单位|"
          r"部署位置|部署环境|存储位置|工作目录|保留期限|保留天数|频率|周期|开关|许可|"
          r"方案|主题色|颜色|计量单位|默认币种|(?:试运行|试点|试用|试跑|预演|联调)位置")
_HEAD = re.compile(r"([\w.-]{2,16}?)的?(" + _FIELD + r")(.+)?")
_CHANGE = r"改为|改用|改到|改成|调整为|调整到|更新为|变更为|切换为|更换为|换成|迁至"
_VALUE = r"[\w.+-]{1,48}"
_ASSERT = re.compile(
    rf"(?:已经|已)?(?:(?:从|由)({_VALUE}?))?({_CHANGE}|仍为|仍是|保持为|仍使用|继续使用|"
    rf"设置为|设为|使用|采用|是|为|:|=|在|于)({_VALUE})")
_WITHDRAW = re.compile(r"(?:已|已经)?(?:撤销|撤回|作废|废止|取消)")
_UNSAFE = re.compile(
    r"比如|举例|例如|拟定|打算|猜想|临时|临近|暂|本次|仅此|仅限|仅当|仅供|此次|这次|今天|今日|"
    r"本周|这周|短期|会话|草案|草稿|条件|除外|例外|否则|无需|不要|助手|转述|提议|拒绝|"
    r"禁止修改|只在|之前|之后|可能|若|尚未|未定|未知|含糊|未核实|疑似|并非|没有|不确定|"
    r"〔|〕|(?i:\b(?:temporary|draft|example|suggestion|maybe|assistant)\b)")
_MULTIPLE = re.compile(r"或|及|同时|且|也可|和|取消|撤回|撤销|作废|未|不|否认|应当|将要|而是")
_DAY = r"(\d{4}[-./年]\d{1,2}[-./月]\d{1,2}日?)(?!\d)"
_START = re.compile(r"^(?:有效期自|自|从|生效日期[: ]*|生效日[: ]*)?" + _DAY + r"(?:起|开始|生效)?[, :]*")
_END = re.compile(r"[, ;(]*(?:有效至|有效期至|截止到?|到期日)[: ]*" + _DAY + r"\)?$")
_DENY = ("locked", "manual", "excluded", "conflict", "conflicts", "metadata", "restricted",
         "isolated", "local_only", "labels_only", "masked", "reconciled", "project_route", "expired")
_ROLES = {"fact": "事实", "entity": "事实", "decision": "决策", "preference": "偏好"}


@dataclass(frozen=True)
class _Claim:
    row: "_Passage"
    subject: str
    attribute: str
    value: str
    old: str
    kind: str
    role: str
    period: str
    domain: str
    applies: str
    hint: str
    review: str
    day: str
    basis: str
    end: str
    span: tuple
    sources: tuple

    @property
    def start(self):
        return self.day if self.basis in ("quote", "event") else ""

    @property
    def priority(self):
        return {"corrected": 2, "confirmed": 1}.get(self.review, 0)

    def ref(self):
        out = dict(self.row.ref(), evidence=self.row.evidence or 1, date=self.day, date_basis=self.basis)
        if self.span:
            out["span"] = list(self.span)
        return out


def _iso(value, offset=0):
    parsed = date(*map(int, re.findall(r"\d+", value)))
    return (parsed + timedelta(days=offset)).isoformat()


def _window(row, event, learning):
    """File dates are display labels only. Explicit end days are inclusive in prose."""
    day, basis, end, text = row.day, row.basis, "", row.statement.rstrip("。! ")
    if m := _END.search(text):
        end, text = _iso(m[1], 1), text[:m.start()].rstrip("。 ")
    if basis == "quote":
        text = re.sub(r"^(?:起|开始|生效)[, :]*", "", text)
    elif m := _START.match(text):
        day, basis, text = _iso(m[1]), "quote", text[m.end():]
        if stop := re.match(r"^(?:至|到)" + _DAY + r"[, :]*", text):
            if end:
                raise ValueError("ambiguous interval")
            end, text = _iso(stop[1], 1), text[stop.end():]
    elif learning:
        stamp = event.get("occurred")
        if type(stamp) is not int or stamp <= 0:
            raise ValueError("missing learning time")
        day, basis = datetime.fromtimestamp(stamp, evolution.ZONE).date().isoformat(), "event"
    if end and basis in ("quote", "event") and day >= end:
        raise ValueError("invalid interval")
    return day, basis, end, text


def _parse(text, label):
    """Require a whole clause and a literal subject. Loose tails can only nominate a pair."""
    text = text.strip()
    prefix = re.match(r"^(?:本人|我)?(更正|纠正|修订|更新|重申|再次确认|补充|追加|撤回|撤销|取消|废止|作废)[:, ]*", text)
    verb = prefix[1] if prefix else ""
    text = text[prefix.end():] if prefix else text
    withdraw = bool(_WITHDRAW.fullmatch(verb))
    if m := re.search(r"(?:的)?(?:规定|规则|要求|决定)?(?:已经|已)?(?:撤销|撤回|作废|废止)$", text):
        withdraw, text = True, text[:m.start()]
    if withdraw:
        text = re.sub(r"(?:的)?(?:规定|规则|要求|决定)$", "", text)
    if re.search(r"\s", text):
        text = re.sub(r"(?<![A-Za-z0-9]) +| +(?![A-Za-z0-9])", "", text)
    edit = verb in ("更正", "纠正", "修订", "更新")
    extra = verb in ("补充", "追加")
    detail = re.fullmatch(r"([^,;]+)[,;](?:另需|另须|追加|另加|补充|还需)([\w.+-]{1,40})", text)
    if detail:
        if _MULTIPLE.search(detail[2]) or re.search(_CHANGE + "|" + _FIELD, detail[2]):
            return
        extra, text = True, detail[1]
    if m := _HEAD.fullmatch(text):
        subject, field, tail = m.groups()
        tail = tail or ""
        if withdraw and not tail:
            return subject, field, "", "", "withdraw"
        if m := re.fullmatch(r"(?:已)?不再(?:使用|采用|是|为|用)(" + _VALUE + r")", tail):
            if re.fullmatch(_VALUE + r"而是" + _VALUE, m[1]):
                return subject, field, "", "", "related"
            if not _MULTIPLE.search(m[1]) and not re.search(_CHANGE, m[1]):
                return subject, field, "", m[1], "withdraw"
            return
        if _MULTIPLE.search(tail):
            return
        if m := _ASSERT.fullmatch(tail):
            old, op, value = m.groups()
            changed = bool(re.fullmatch(_CHANGE, op))
            if (old and not changed or re.search(_CHANGE, value) or
                    (withdraw or extra) and (changed or edit or old)):
                return
            if withdraw:
                return subject, field, "", value, "withdraw"
            kind = "supplement" if extra else "change" if changed or edit else "initial"
            return subject, field, value, old or "", kind
        if m := re.fullmatch(r"(?:另支持|还支持|增加|追加|新增|另加)(" + _VALUE + r")", tail):
            if not withdraw and not edit:
                return subject, field, "", "", "supplement"
        # No guessed value or polarity. The local model-review queue may
        # compare two self-contained clauses naming this exact field.
        if re.fullmatch(r"[\w.+-]{2,60}", tail) and not withdraw:
            return subject, field, "", "", "related"
        return
    if withdraw or _MULTIPLE.search(text):
        return
    if pref := review.preference(text):
        (subject, field), value = pref
        return subject, field, value, "", "change" if edit else "initial"
    if m := re.fullmatch(r"([\w.-]{2,16}?)(?:已经|已)?(改为|调整为|设为|仍为|:)?(开启|关闭|启用|禁用|允许|禁止)", text):
        name, op, mode = m.groups()
        edit = edit or op in ("改为", "调整为")
        field = "许可" if mode in ("允许", "禁止") else "开关"
        return name, field, "on" if mode in ("允许", "开启", "启用") else "off", "", "change" if edit else "initial"
    if label and text.startswith(label) and (m := re.fullmatch(r"(另需|另须|还需)?保留([\w.-]{1,30})", text[len(label):])):
        return label, "保留项", "" if m[1] else m[2], "", "supplement" if extra or m[1] else "initial"


def _eligible(card, plan, a, row):
    p = plan.get("project") or {}
    event = card["event"]
    if (any(obj.get(k) for obj in (card, a, plan, p) for k in _DENY)
            or card.get("bucket") == "review" or card.get("decision") in ("reject", "rejected", "undone")
            or plan.get("model") in ("declined", "conflict", "rejected", "pending", "queued")
            or set(plan.get("steps", ())) & {"hold", "review", "reject", "locked"}
            or (plan.get("brain") or {}).get("action") in ("review", "hold", "reject")
            or p and (p.get("state") != "linked" or not row.project)
            or not row.project and (card.get("topic") or card.get("project_keys"))
            or type(row.revision) is not int or row.revision < 1
            or not row.event or event.get("note") != row.uid or event.get("revision") != row.revision
            or event.get("scope") != "private" or event.get("status") != "active"
            or a.get("branch_verified") is False or a.get("review") in ("review", "rejected", "undone")
            or card.get("lifecycle") in ("core", "expired", "pending", "L0", "L3", "L4")
            or a.get("lifecycle") in ("core", "expired", "pending", "L0", "L3", "L4")
            or not a and card.get("kind") not in _ROLES):
        return False
    if a:
        if (event.get("source") != "historical" or not row.subject or not a.get("origin_id")
                or row.period not in ("持续有效", "历史状态") or row.role not in ("偏好", "规则", "纠正", "决策", "事实")
                or a.get("domain") not in astra_full.DOMAINS or a.get("applies", "") not in ("", *astra_full.APPLIES)
                or a.get("applies") == "适用范围待核实"
                or row.project and a.get("project_hint") and a["project_hint"] != row.project):
            return False
    elif event.get("source") != "learning" or not event.get("source_event"):
        return False
    return (len(row.text) <= 240 and not _UNSAFE.search(row.text)
            and not project_evidence._UNCERTAIN.search(row.text) and not review._CONDITION.search(row.text)
            and not agent_routing._DANGER.search(row.text))


def _claim(row, card, plan):
    a, event = card.get("astra") or {}, card["event"]
    if not _eligible(card, plan, a, row):
        return
    learning = card.get("learning") or {}
    manual = card.get("fact_review")
    state = ""
    if manual is not None:
        if (not isinstance(manual, dict) or manual.get("id") != row.uid
                or type(manual.get("revision")) is not int or manual["revision"] != row.revision
                or manual.get("state") not in ("corrected", "confirmed")):
            return
        state = manual["state"]
    if not a:
        if (not isinstance(learning, dict) or not isinstance(learning.get("subject"), str)
                or learning.get("origin") != "user" or not learning.get("subject")
                or learning.get("op") not in ("correct", "confirm", "remember", "extend")
                and not (learning.get("op") == "propose" and learning.get("approved") is True)):
            return
        if learning["op"] == "correct":
            state = "corrected"
        elif learning.get("approved") is True and not state:
            state = "confirmed"
    try:
        day, basis, end, text = _window(row, event, not a)
    except (ValueError, OverflowError, OSError):
        return
    label = row.subject if a else learning["subject"]
    result = _parse(text, label)
    if not result or agent_tools.local_only(row.text):
        return
    subject, field, value, old, kind = result
    # Different Astra highlight lengths are okay only if the *entire* parsed
    # subject matches between sources. A field label or a value is insufficient.
    if (not isinstance(label, str) or not (label in subject or
            label in (subject + field, subject + "的" + field) or subject in label and label in text)
            or not a and label not in (subject, subject + field, subject + "的" + field)
            or evolution._ATTRIBUTION.search(subject) or _MULTIPLE.search(subject)
            or subject not in ("日报", "周报", "月报", "我的") and (
                managed_evidence.ambiguous_subject(subject) or evolution._GENERIC_CN.fullmatch(subject)
                or subject.casefold() in evolution._GENERIC or subject.isdigit())):
        return
    span = a.get("span")
    if span is not None and (not isinstance(span, (tuple, list)) or len(span) != 3
            or any(type(i) is not int for i in span) or not 0 <= span[0] < span[1] <= span[2]
            or span[1] - span[0] != len(a["quote"])):
        return
    if not a:
        span = (0, len(card["body"]), len(card["body"]))
        if learning["op"] == "extend":
            kind = "supplement"
    if state == "corrected" and kind == "initial":
        kind = "change"
    sources = tuple((k, v) for k, v in (("event", row.event), ("source", event.get("source_event")),
                    ("origin", a.get("origin_id"))) if v)
    return _Claim(row, subject, field, value, old, kind, row.role or _ROLES[card["kind"]],
                  row.period or "持续有效", a.get("domain", ""), a.get("applies", ""),
                  a.get("project_hint", "") if not row.project else "", state, day, basis, end,
                  tuple(span or ()), sources)


def _groups(claims):
    buckets = defaultdict(list)
    for c in claims:
        buckets[c.row.project, c.row.branch, c.subject, c.attribute, c.hint].append(c)
    for key, bucket in sorted(buckets.items()):
        # Learning receipts do not carry Astra tags. A missing dimension can
        # match at most one observed context. It must never bridge two of them.
        contexts = {(c.domain, c.applies, c.role) for c in bucket if c.domain and c.role != "纠正"}
        groups = defaultdict(list)
        for c in bucket:
            context = (c.domain, c.applies, c.role)
            if not c.domain or c.role == "纠正":
                matches = [k for k in contexts if (not c.domain or k[:2] == context[:2])
                           and (c.role in ("纠正", k[2]) or c.role == "事实" and k[2] == "规则")]
                if len(matches) > 1:
                    continue
                if matches:
                    context = matches[0]
            groups[context].append(c)
        for (domain, applies, _), members in sorted(groups.items()):
            if len(members) > 1:
                yield dict(project=key[0], branch=key[1], subject=key[2], attribute=key[3],
                           domain=domain, applies=applies), members


def _ordered(members):
    # Never choose between incompatible copies of one source. Identical
    # copies of one event have one witness, regardless of device or label.
    origins = defaultdict(set)
    for c in members:
        for origin in c.sources:
            origins[origin].add(c.row.text)
    seen = set()
    distinct = []
    for c in sorted(members, key=lambda c: (-c.priority, c.row.uid)):
        if seen.intersection(c.sources) or any(len(origins[k]) > 1 for k in c.sources):
            continue
        distinct.append(c)
        seen.update(c.sources)
    distinct.sort(key=lambda c: (c.start or "~", c.period != "历史状态", bool(c.old),
                                 c.kind in ("supplement", "withdraw"), -c.priority, c.row.uid))
    if len(distinct) == 2:
        a, b = distinct
        if a.old and a.old == b.value and not b.start and not b.old:
            distinct.reverse()
    return distinct


def _candidates(meta, ordered, edges):
    previous, seen = None, set()
    for c in ordered:
        fingerprint = c.row.text.rstrip("。")
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        if previous and frozenset((previous.row.uid, c.row.uid)) not in edges:
            same = c.value and c.value == previous.value
            kind = c.kind
            if kind == "initial":
                kind = "conflict" if previous.value else "related"
            if not same or kind == "supplement":
                yield dict(**meta, kind=kind, refs=[previous.ref(), c.ref()])
        previous = c


def _reviews(edges):
    # Reviews are tied to live revisions by _daily. A dispute must not vanish
    # merely because its other side cannot be parsed into a typed claim.
    states, disputed = {}, set()
    for pair, edge in edges.items():
        for uid in pair:
            if edge["state"] == "accepted" or uid not in states:
                states[uid] = edge["state"]
        if edge["kind"] == "conflict":
            disputed.update(pair)
    return states, disputed


def _chain(meta, ordered, reviews, today):
    states, disputed = reviews
    refs = []
    seen = set()
    head = active = None
    conflict_rank = -1
    for c in ordered:
        ref = dict(c.ref(), kind=c.kind, status="pending", valid_from=c.start, valid_to=c.end,
                   role=c.role, period=c.period, review=c.review or states.get(c.row.uid, ""))
        refs.append(ref)
        if c.start and c.start > today:
            continue
        if c.row.uid in disputed and not c.priority:
            ref.update(kind="conflict")
            conflict_rank = max(conflict_rank, c.priority)
            continue
        fingerprint = c.row.text.rstrip("。")
        if fingerprint in seen and not c.priority:
            ref.update(kind="duplicate", status="supporting")
            continue
        seen.add(fingerprint)
        historical = c.period == "历史状态" or bool(c.end and c.end <= today)
        if historical:
            ref.update(status="historical")
        if head is None:
            if c.kind in ("withdraw", "supplement"):
                continue
            head, active = c, ref
            continue
        later = bool(c.start and head.start and c.start > head.start)
        exact = bool(c.old and c.old == head.value and not (
            c.start and head.start and c.start < head.start))
        elapsed = bool(head.end and c.start and head.end <= c.start)
        stronger = c.priority > head.priority
        # Only an explicit correction can override a confirmed intervention.
        # An accepted daily relation is not an accepted fact.
        protected = head.priority > c.priority or bool(head.priority and c.review != "corrected")
        if historical and active["status"] != "historical":
            continue
        if c.kind == "supplement":
            if not historical and (not c.value or c.value == head.value) and later and head.kind != "withdraw" and not elapsed:
                ref.update(status="supporting")
            continue
        if c.value and head.value == c.value and not elapsed:
            ref.update(kind="reaffirm", status="historical" if historical else "supporting")
            if not historical and (stronger or active["status"] == "historical" and later):
                if active["status"] != "historical":
                    active.update(status="supporting")
                head, active = c, ref
            continue
        transition = (c.kind in ("change", "withdraw") and (exact or not c.old and later)
                      and (head.kind != "withdraw" or c.kind == "change" and c.priority))
        if ((not protected or elapsed) and (conflict_rank < 0 or c.priority) and (transition or elapsed or stronger)
                and (not c.old or exact) and (not historical or active["status"] == "historical")):
            active.update(status="historical")
            if c.start and (later or not head.start) and not elapsed:
                active["valid_to"] = c.start
            if c.kind == "initial" and not elapsed:
                ref["kind"] = "change"
            head, active = c, ref
            continue
        if not historical:
            ref.update(kind="conflict", status="pending")
            conflict_rank = max(conflict_rank, c.priority)
    current = None
    if head and active["status"] != "historical" and head.priority > conflict_rank:
        if head.kind == "withdraw":
            active.update(status="withdrawn")
        elif head.start or head.priority or head.kind == "change" and head.old:
            active.update(status="current")
            current = active
    pending = [r for r in refs if r["status"] == "pending"]
    status = ("current" if current else "withdrawn" if active and active["status"] == "withdrawn" else
              "conflict" if conflict_rank >= 0 else "pending" if pending else "historical")
    return dict(**meta, status=status, current=current, pending=pending, refs=refs)


def project(rows, cards, plans, declined, edges, *, candidates=False):
    """Return disposable chains, or review pairs for a separate authorized caller."""
    claims = []
    for uid, row in rows.items():
        if uid not in declined and (claim := _claim(row, cards[uid], plans.get(uid, {}))):
            if candidates or claim.kind != "related":
                claims.append(claim)
    reviews = _reviews(edges)
    today = evolution._now().astimezone(evolution.ZONE).date().isoformat()
    out = []
    for meta, members in _groups(claims):
        ordered = _ordered(members)
        if len(ordered) > 1:
            if candidates:
                out.extend(_candidates(meta, ordered, edges))
            else:
                out.append(_chain(meta, ordered, reviews, today))
    return out
