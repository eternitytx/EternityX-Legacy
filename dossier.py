"""Statement metadata is bound to an exact note revision, never inferred from visibility."""

import datetime as dt
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

SCHEMA = """
CREATE TABLE IF NOT EXISTS project_records(
    note TEXT NOT NULL, revision INTEGER NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(note,revision),
    FOREIGN KEY(note,revision) REFERENCES revisions(note,revision)
);
CREATE INDEX IF NOT EXISTS handoff_topic_branch ON project_records(
    json_extract(payload,'$.topic'), json_extract(payload,'$.branch'),
    json_extract(payload,'$.stage'), note, revision
);
"""


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    topic: str = Field(min_length=1, max_length=80)
    stage: Literal[
        "unknown", "proposed", "decided", "implemented", "tested", "released", "accepted"
    ] = "unknown"
    evidence: str = Field(default="", max_length=300)
    branch: str = Field(default="", max_length=120)
    certainty: Literal["reported", "confirmed"] = "reported"


def validate(value, actor, scope, sensitive):
    if value is None:
        return None
    if scope != "private" or not actor["private"]:
        raise PermissionError("档案仅限个人空间")
    try:
        record = Record.model_validate(value).model_dump()
    except ValidationError:
        raise ValueError("项目记录字段无效") from None
    for key, text in record.items():
        if re.search(r"[\x00-\x1f\x7f]|recall-key://|\.recallkey|/Users/|/home/", text, re.I):
            raise ValueError("项目记录不接受控制字符、凭据引用或个人路径")
        record[key] = text.strip()
    if not record["topic"] or sensitive(" ".join(record.values())):
        raise ValueError("项目名为空或含有敏感内容")
    confirmed = record["certainty"] == "confirmed"
    if confirmed and actor["access"] != "studio":
        raise PermissionError("只有本人在管理界面可以确认")
    if (confirmed or record["stage"] not in ("unknown", "proposed")) and not record["evidence"]:
        raise ValueError("请填写支持这一阶段或确认的证据")
    return record


def lookup(db, uid, revision):
    row = db.execute(
        "SELECT payload FROM project_records WHERE note=? AND revision=?", (uid, revision)
    ).fetchone()
    return json.loads(row[0]) if row else None


def rows(db, actor, active_only, *, group=None):
    if actor["access"] not in ("studio", "read", "write") or not actor["private"]:
        return
    # Start scoped comparisons at the topic/branch index instead of probing
    # project_records once for every active note in the space.
    source = "project_records p CROSS JOIN notes n" if group else "notes n JOIN project_records p"
    sql = f"""SELECT n.*, p.payload FROM {source}
             ON p.note=n.id AND p.revision=n.revision
             WHERE n.project=? AND n.owner=? AND n.scope='private'"""
    params = (actor["project"], actor["user"])
    if group is not None:
        sql += """ AND json_extract(p.payload,'$.topic')=?
                   AND json_extract(p.payload,'$.branch')=?"""
        params += group
    if active_only or actor["access"] != "studio":
        sql += " AND n.status='active'"
    yield from db.execute(sql + " ORDER BY n.updated DESC,n.id DESC", params)


def current(store, actor):
    items = []
    with store.db() as db:
        for row in rows(db, actor, True):
            note = dict(row)
            meta = json.loads(note.pop("payload"))
            items.append(dict(store.public(note, actor), record=meta))
    return {"version": 1, "items": items}


class TimelineQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    topic: str = Field(min_length=1, max_length=80)
    branch: str = Field(max_length=120)
    as_of: str = Field(max_length=32)

    def matches(self, record):
        return record and record["topic"] == self.topic and record["branch"] == self.branch


def _utc(value):
    # fromisoformat alone accepts date-only values, arbitrary separators and overflowing minutes.
    if not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}"
        r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])",
        value,
    ):
        raise ValueError("请使用带时区的 ISO 8601 时间")
    try:
        return dt.datetime.fromisoformat(value).astimezone(dt.timezone.utc)
    except (ValueError, OverflowError):
        raise ValueError("时间无效或超出范围") from None


def _at(db, current, cutoff):
    # Reverse primary-key scan includes revisions without metadata and breaks timestamp ties.
    for revision, raw in db.execute(
        "SELECT revision,record FROM revisions WHERE note=? AND revision<=? ORDER BY revision DESC",
        (current["id"], current["revision"]),
    ):
        note = json.loads(raw)
        updated = _utc(note["updated"])
        if updated > cutoff:
            continue
        if (
            note["revision"] == revision
            and all(note[k] == current[k] for k in ("id", "owner", "project", "scope", "status"))
        ):
            # Restrict legacy JSON to note columns. Studio may see only the current source ID.
            public_note = {k: note[k] for k in current.keys() if k != "payload" and k in note}
            if note.get("origin") != current["origin"]:
                public_note["origin"] = ""
            return updated, public_note
        break


def timeline(store, actor, query):
    if actor["access"] != "studio":
        raise PermissionError("仅限管理界面")
    for field in (query.topic, query.branch):
        if field != field.strip() or re.search(r"[\x00-\x1f\x7f]", field):
            raise ValueError("项目名或分支无效")
    cutoff = _utc(query.as_of)
    visible = {}
    with store.db() as db:
        db.execute("BEGIN")  # Pin current authorization and revision lookups to one snapshot.
        for current in rows(db, actor, True):
            if not query.matches(json.loads(current["payload"])):
                continue
            selected = _at(db, current, cutoff)
            if not selected:
                continue
            updated, note = selected
            record = lookup(db, note["id"], note["revision"])
            if query.matches(record):
                visible[note["id"]] = (updated, dict(store.public(note, actor), record=record))

    items = []
    for uid in sorted(visible, key=lambda i: (visible[i][0], i), reverse=True):
        item = visible[uid][1]
        item["related"] = [i for i in item["related"] if i in visible]
        items.append(item)
    return {"version": 1, "as_of": cutoff.isoformat(), "items": items}


def _private_record(db, actor, uid):
    return db.execute(
        """SELECT n.*, p.payload FROM notes n JOIN project_records p
           ON p.note=n.id AND p.revision=n.revision
           WHERE n.id=? AND n.project=? AND n.owner=? AND n.scope='private'
           AND n.status IN ('active','draft','archived')""",
        (uid, actor["project"], actor["user"]),
    ).fetchone()


def _history_record(payload, actor, sensitive):
    try:
        return validate(json.loads(payload), actor, "private", sensitive)
    except ValueError:
        return None


def _history_note(raw, revision, current, sensitive):
    # Store.public removes internal fields but otherwise forwards arbitrary keys.
    fields = (
        "id", "owner", "client", "title", "body", "kind", "scope", "status", "created", "updated"
    )
    try:
        note = json.loads(raw)
        if (
            not isinstance(note, dict)
            or note.get("revision") != revision
            or note.get("status") not in ("draft", "active", "archived")
            or any(note.get(k) != current[k] for k in ("id", "owner", "project", "scope"))
        ):
            return None
        safe = {k: note[k] for k in fields}
        content = " ".join(safe.values())
        related = note.get("related", "[]")
        json.loads(related)  # Validate before Store.public decodes the stored list.
    except (KeyError, TypeError, ValueError):
        return None
    if sensitive(content) or re.search(r"recall-key://|\.recallkey", content, re.I):
        return None
    origin = current["origin"] or ""
    if origin != note.get("origin") or not re.fullmatch(r"(?:ov-)?[0-9a-f]{16}", origin):
        origin = ""
    safe.update(revision=revision, origin=origin, related=related)
    return safe


# History-only annotation. A plan must be named, not guessed from the title,
# a revision number, or a change of wording in the rationale.
_PLAN = r"(?:方案[ ]?[A-Za-z0-9_.+-]{1,24}|方案[甲乙丙丁戊己庚辛壬癸一二三四五六七八九十]|[\w.+-]{1,16}方案)"
_OLD = rf"(?P<old>{_PLAN}|此前决定|上一版决定|原决定)"
_NEW = rf"(?P<new>{_PLAN})"
_SWITCH = r"(?:改用|改为(?:采用)?|切换到|替换为)"
_DROP = r"(?:放弃|弃用|废弃|不再采用)"
_REPLACEMENTS = tuple(re.compile(pattern) for pattern in (
    rf"{_DROP}{_OLD}[，,；;](?:决定)?{_SWITCH}{_NEW}",
    rf"{_SWITCH}{_NEW}[，,；;]{_DROP}{_OLD}",
    rf"(?:从|由|将){_OLD}{_SWITCH}{_NEW}",
    rf"(?:用|以){_NEW}(?:替代|取代|替换){_OLD}",
))
_ADOPT = re.compile(rf"(?:采用|选用|选择|使用){_NEW}")
_CAUSE = re.compile(r"(?:原因(?:是|为|[：:])|理由(?:是|为|[：:])|因为|由于)\s*(?P<why>.+)")
_DOUBT = re.compile(r"假设|如果|假如|可能|计划|建议|考虑|拟用|拟改|是否|尚未决定|待定|待确认|"
                    r"待核|未确认|未决定|不确定|不明|未知|暂无|撤销|作废|据说|示例|举例|[？?]")


def _plan_name(value):
    name = value.removeprefix("方案").removesuffix("方案").strip()
    if (not name or name in ("原", "旧", "新", "此", "该", "前", "另一", "其他")
            or re.search("方案|或|与|以及|和|放弃|采用|改用|替代|决定", name)):
        return None
    return name


def _decision(item):
    topic = item["record"]["topic"]
    prefix = re.compile(rf"^(?:{re.escape(topic)}(?:项目)?)?(?:我|本人)?(?:已)?(?:决定|确认)?[：:]?")
    if _DOUBT.search(item["title"]):
        return None
    choices, reasons = set(), []
    for field, text in (("body", item["body"]), ("evidence", item["record"]["evidence"])):
        if _DOUBT.search(text):
            return None
        recognized = unrelated = False
        for match in re.finditer(r"[^。！!\n]+[。！!]?", text):
            quote = match.group().strip()
            if not quote:
                continue
            statement = quote.rstrip("。！!")
            cause = _CAUSE.fullmatch(statement)
            standalone = bool(cause)
            if not standalone:
                # Retain the complete original sentence even for an inline reason.
                parts = re.split(r"[，,；;](?=原因[是为：:]|理由[是为：:]|因为|由于)", statement, maxsplit=1)
                if len(parts) == 2:
                    statement, tail = parts
                    cause = _CAUSE.fullmatch(tail)
                    if not cause:
                        return None
            if cause:
                why = cause["why"].strip()
                if (len(quote) > 160 or len(why) < 3 or not re.search(r"\w", why)
                        or re.search(r"放弃|弃用|改用|替代|改为|因为|原因|理由|另一个项目|未说明|未提供|不详|省略|待补", why)):
                    return None
                reasons.append((field, quote))
                recognized = True
                if standalone:
                    continue
            statement = prefix.sub("", statement).strip()
            for pattern in (*_REPLACEMENTS, _ADOPT):
                parsed = pattern.fullmatch(statement)
                if parsed:
                    recognized = True
                    choices.add((parsed.groupdict().get("old"), parsed["new"]))
                    break
            else:
                unrelated = True
                if re.search(r"方案|改用|采用|放弃|撤回|替代|切换|决定改", statement):
                    return None
        # A separate receipt label is fine, but an intervening statement
        # could make the reason refer to a different subject.
        if recognized and unrelated:
            return None
    if len(choices) != 1 or len(reasons) > 1:
        return None
    old, new = choices.pop()
    return old, _plan_name(new), reasons


def _decision_changes(items):
    # Match only adjacent entries after all historical visibility checks.
    for current, previous in zip(items, items[1:]):
        if (current["revision"] != previous["revision"] + 1
                or any(i["status"] != "active" or i["record"]["stage"] != "decided"
                       for i in (current, previous))):
            continue
        after = _decision(current)
        if not after or not all(after):
            continue
        old, new, reasons = after
        before = _decision(previous)
        if not before or not before[1] or before[1] == new:
            continue
        if old.endswith("决定"):
            if current["title"] != previous["title"]:
                continue
        elif _plan_name(old) != before[1]:
            continue
        field, reason = reasons[0]
        current["decision_change"] = dict(previous_revision=previous["revision"], reason=reason, field=field)


def record_history(store, actor, uid):
    # Store imports dossier for write validation. Apply the same credential guard on legacy reads.
    from memory import secret

    if actor["access"] != "studio" or not actor["private"]:
        raise PermissionError("仅限本人在私人管理界面查询")
    items = []
    with store.db() as db:
        db.execute("BEGIN")
        current = _private_record(db, actor, uid)
        anchor = current and _history_record(current["payload"], actor, secret)
        if not anchor:
            raise LookupError("没有可读取的项目档案")

        def matches(meta):
            return meta and all(meta[k] == anchor[k] for k in ("topic", "branch"))

        links = {}

        def visible(target):
            if not isinstance(target, str) or target == uid:
                return False
            if target not in links:
                row = _private_record(db, actor, target)
                links[target] = bool(
                    row and row["status"] == "active"
                    and matches(_history_record(row["payload"], actor, secret))
                )
            return links[target]

        revisions = db.execute(
            """SELECT r.revision, r.record, p.payload FROM revisions r JOIN project_records p
               ON p.note=r.note AND p.revision=r.revision
               WHERE r.note=? AND r.revision<=? ORDER BY r.revision DESC""",
            (uid, current["revision"]),
        )
        for revision, raw, payload in revisions:
            meta = _history_record(payload, actor, secret)
            if not matches(meta):
                continue
            note = _history_note(raw, revision, current, secret)
            if not note:
                continue
            item = store.public(note, actor)
            related = item["related"]
            item["related"] = [i for i in related if visible(i)] if isinstance(related, list) else []
            items.append(dict(item, record=meta))
    _decision_changes(items)
    return {"version": 1, "items": items}
