"""Atomic memory decisions. A similarity score alone never replaces a source."""

import json
import re
import time

import agent_tools
import automatic
import evolution
import learn_store as records
from memory import digest, new_id, stamp
import project_evidence
import ranking


WRITTEN = ("added", "updated", "merged", "retired", "restored")
OUTCOMES = dict(add="added", update="updated", merge="merged", retire="retired")
APPROVED = "本人审核通过 · "


def key(text):
    return re.sub(r"[\s,。.!?，！？、；;：:]+", "", ranking.normalize(text))


def source(db, who, uid, revision=0, *, archived=False):
    if not uid:
        return None
    row = db.execute("""SELECT * FROM notes n WHERE n.project=? AND n.owner=? AND n.id=?
        AND n.scope='private' AND n.status IN ('active',?) AND NOT EXISTS (
            SELECT 1 FROM agent_private a WHERE a.note=n.id AND a.owner=n.owner AND a.project=n.project)
        """, (*who, uid, "archived" if archived else "active")).fetchone()
    if (not row or revision and row["revision"] != revision or agent_tools.record_for(db, row)
            or not automatic.may_inject(row, None)):
        return None
    return row


def version(db, who, note, rev):
    if not rev:
        return None
    data = db.execute("SELECT record FROM revisions WHERE note=? AND revision=?", (note, rev)).fetchone()
    if not data:
        return None
    row = json.loads(data[0])
    if ((row["project"], row["owner"]) != who or row["scope"] != "private" or row["id"] != note
            or row["status"] not in ("active", "archived") or row["revision"] != rev
            or agent_tools.record_for(db, row) or not automatic.may_inject(row, None)):
        return None
    return row


def stale(message="来源或授权已变化，请刷新后重新核对。"):
    raise records.Stale(message)


def _statement(text):
    # Loose matching finds possible targets; exact equality must not erase version separators.
    return ranking.normalize(text).rstrip("。.!！")


def _value(subject, value):
    value = ranking.normalize(value)
    # Only normalize exact language names for this one personal slot. Codes,
    # project identifiers and qualified variants retain their original scope.
    if subject == "我的默认语言":
        return {"english": "英文", "英语": "英文", "chinese": "中文",
                "japanese": "日语", "日文": "日语"}.get(value, value)
    return value


def _single_value(subject, body):
    original = automatic.single_value(subject, body)
    if not original and subject == "我的默认语言":
        match = re.fullmatch(r"my (?:default|preferred) language is (english|chinese|japanese)[.]?",
                             body.strip(), re.I)
        if match:
            original = match[1]
    return _value(subject, original)


def _merge_value(subject, body):
    """Require a matching leading value per line, without a second change of value."""
    if not subject:
        return ""
    field = subject.rsplit("的", 1)[-1]
    result = ""
    for line in body.splitlines():
        claim, *details = re.split(r"[,，。;；]", line)
        value = _single_value(subject, claim)
        if not value or result and value != result:
            return ""
        for detail in details:
            # An omitted subject in another clause need not imply agreement.
            if field in detail or re.search(
                r"部署|运行[在于]|现[在已]|目前|实际|原先|之前|原来|旧的|改用|迁至|迁到|"
                r"不再|改为|改成|而是|不过|但是|仍然|曾经|^(?:在|是|为|由)", detail.strip()
            ):
                return ""
        result = value
    return result


def _earlier(item, row):
    """Manual decisions take effect when reviewed, not when the original event occurred."""
    if row["learned_at"] and item["occurred"] < row["learned_at"]:
        return True
    if (row["history_action"] in ("undo", "restore", "restore_version")
            or (row["learned_reason"] or "").startswith(APPROVED)):
        at = row["history_time"]
        return bool(at and (item["occurred"] < at
                            or item["occurred"] == at and item["client"] != row["learned_client"]))
    return False


_TIMING = """e.occurred AS learned_at,e.client AS learned_client,e.reason AS learned_reason,
             h.action AS history_action,CAST(strftime('%s', h.at) AS INTEGER) AS history_time"""


def _archived(db, who, item):
    """A retired or undone fact remains retired even if a replay changes its wording."""
    subject = item["subject"]
    value = _single_value(subject, item["body"])
    branch = records.branch_of(item)
    note_scope, note_args = records.branch_filter(branch)
    event_scope, event_args = records.branch_filter(branch, event=True)
    rows = db.execute("""SELECT n.body,e.body AS prior,e.fingerprint,e.revision=n.revision AS latest,""" + _TIMING + """
        FROM learn_events e JOIN notes n ON n.id=e.note AND n.owner=e.owner AND n.project=e.project
        LEFT JOIN learn_history h ON h.note=n.id AND h.revision=n.revision
        WHERE e.project=? AND e.owner=? AND e.applied_revision>0
        AND n.scope='private' AND n.status='archived'
        AND (e.fingerprint=? OR (?<>'' AND e.subject=?))""" + note_scope + event_scope,
        (*who, item["fingerprint"], subject, subject, *note_args, *event_args))
    return any(row["fingerprint"] == item["fingerprint"]
               or row["latest"] and _earlier(item, row)
               or value and (value == _single_value(subject, row["prior"])
                             or value == _single_value(subject, row["body"])
                             or value in automatic.slot_values(subject, row["body"])) for row in rows)


def _distinct_subjects(one, two):
    if not one or not two or "的" not in one or "的" not in two:
        return False
    a, a_field = one.rsplit("的", 1)
    b, b_field = two.rsplit("的", 1)
    if a_field != b_field or key(a) == key(b):
        return False
    # Similar names or embeddings cannot turn service 12 into service 21.
    ids = [re.findall(r"[0-9]+", text) for text in (a, b)]
    return bool(all(ids) and ids[0] != ids[1])


def superseded(db, who, item):
    """An offline add must not undo a newer correction that arrived first.

    The two hosts do not share a monotonic clock. If an unresolved correction
    and an add tie to the second, keep the correction for explicit review. Do
    not reorder an ordinary sequential batch already accepted by the server.
    """
    if not item["subject"]:
        return False
    scope, args = records.branch_filter(records.branch_of(item), event=True)
    return db.execute("""SELECT 1 FROM learn_events e
        WHERE e.project=? AND e.owner=? AND e.subject=? AND e.id<>?
        AND e.origin='user' AND e.channel IN ('codex','hermes')
        AND e.op IN ('correct','forget') AND e.status IN
            ('queued','running','pending','failed','updated','retired','restored','added')
        AND (e.occurred>? OR (e.occurred=? AND e.status='pending' AND e.note=''))
        AND (e.status NOT IN ('queued','running') OR
             e.rowid < (SELECT rowid FROM learn_events WHERE id=?))""" + scope + " LIMIT 1",
        (*who, item["subject"], item["id"], item["occurred"], item["occurred"], item["id"], *args)
    ).fetchone() is not None


def _occupied(db, who, subject, body, branch, exclude):
    """Restoring one revision must not duplicate a different active record in this branch."""
    scope, args = records.branch_filter(branch)
    title = subject + records.BRANCH_MARK + branch if branch else subject
    return db.execute("""SELECT 1 FROM notes n WHERE n.project=? AND n.owner=?
        AND n.scope='private' AND n.status='active' AND n.id<>? AND
        (n.body=? OR (?<>'' AND (n.title=? OR EXISTS (
            SELECT 1 FROM learn_events e WHERE e.note=n.id AND e.revision=n.revision
            AND e.subject=? AND e.owner=n.owner AND e.project=n.project))))""" + scope + " LIMIT 1",
        (*who, exclude, body, subject, title, subject, *args)).fetchone() is not None


def can_create(db, who, item):
    """Do not approve a stale 'add' after a different turn filled or retired that slot."""
    return (records.branch_of(item) is not None
            and not superseded(db, who, item) and not _archived(db, who, item)
            and _available(db, who, item, item["body"]))


def _available(db, who, item, body, exclude=""):
    subject = item["subject"]
    return (len(automatic.slot_values(subject, body)) <= 1
            and not _occupied(db, who, subject, body, records.branch_of(item), exclude))


def _same_branch(item, *rows):
    branch = records.branch_of(item)
    return branch is not None and all(row and records.branch_of(row) == branch for row in rows)


def can_change(db, who, item, current):
    if (not current or current["status"] != "active" or not _same_branch(item, current)
            or current["revision"] != item["previous_revision"]):
        return False
    return item["action"] == "retire" or (
        item["action"] in ("merge", "update")
        and _available(db, who, item, item["body"], current["id"]))


def look_up(db, store, item, embedding):
    """Intersect semantic and slot matches with the same live owner/revision boundary."""
    actor = records.as_actor(item)
    who = records.identity(actor)
    hidden = [uid for uid, w in evolution.hints(db, actor).items() if w <= 0]
    where = """n.project=? AND n.owner=? AND n.scope='private' AND n.status='active'
               AND n.id NOT IN (SELECT value FROM json_each(?))
               AND NOT EXISTS (SELECT 1 FROM agent_private p WHERE p.note=n.id
                   AND p.project=n.project AND p.owner=n.owner)
               AND NOT EXISTS (SELECT 1 FROM project_records p WHERE p.note=n.id AND p.revision=n.revision)"""
    scope, params = records.branch_filter(records.branch_of(item))
    where += scope
    args = (*who, json.dumps(hidden), *params)
    hits = ranking.rank(db, (where, args), item["body"], embedding, 12, store.encoder.key,
                        store.features, store.vectors)
    scores = {uid: sim for _, uid, sim, _, _ in hits}
    matches = db.execute("""SELECT n.*,e.subject AS slot,""" + _TIMING + """
         FROM notes n LEFT JOIN learn_events e ON e.note=n.id AND e.revision=n.revision
         AND e.project=n.project AND e.owner=n.owner
         AND e.status IN ('added','merged','updated','restored','undone')
         LEFT JOIN learn_history h ON h.note=n.id AND h.revision=n.revision
         WHERE """ + where + """ AND (n.id IN (SELECT value FROM json_each(?))
            OR (?<>'' AND (e.subject=? OR n.title=?)) OR n.body=? OR n.title=?
            OR (?<>'' AND instr(n.body,?)>0))
         ORDER BY n.updated DESC, n.id LIMIT 80""",
         (*args, json.dumps(list(scores)), item["subject"], item["subject"], item["subject"],
          item["body"], item["title"], item["prior_hint"], item["prior_hint"]))
    exact, related, uncertain = [], [], []
    slot = key(item["subject"])
    previous = key(item["prior_hint"])
    incoming = _statement(item["body"])
    scalar = _single_value(item["subject"], item["body"])
    for row in matches:
        if not _same_branch(item, row) or not automatic.may_inject(row, None):
            continue
        plain = row["title"].partition(records.BRANCH_MARK)[0]
        body, title = key(row["body"]), key(plain)
        if _distinct_subjects(item["subject"], row["slot"] or plain):
            continue
        same = bool(slot and slot in (key(row["slot"] or ""), title))
        same = same or bool(slot and len(slot) >= 4 and slot in body)
        if (incoming == _statement(row["body"])
                or (same and incoming in {_statement(t) for t in row["body"].splitlines()})
                or (scalar and scalar == _single_value(item["subject"], row["body"]))):
            exact.append(row)
            continue
        earlier = bool(previous and len(previous) >= 2 and previous in body)
        shared = ranking.terms(item["body"]) & ranking.terms(row["body"])
        close = scores.get(row["id"], -1) >= .89 and len(shared) >= 2
        if same or (earlier and (len(shared) >= 2 or (slot and slot in title))):
            related.append(row)
        elif close or title == key(item["title"].partition(records.BRANCH_MARK)[0]):
            uncertain.append(row)
    return exact, related, uncertain


def _repeated(db, who, item):
    """One host event is one observation, even across skewed replay clocks."""
    pref = records.settings(db, who)
    since = max(pref["since"], item["occurred"] - 60 * 86400)
    rows = db.execute("""SELECT event,client,occurred,id FROM learn_events
        WHERE project=? AND owner=? AND fingerprint=? AND op='repeat' AND origin='user'
        AND channel IN ('codex','hermes') AND occurred BETWEEN ? AND ?
        AND (id=? OR (status='ignored' AND reason='稳定性样本不足'))
        ORDER BY occurred DESC,rowid DESC""",
        (*who, item["fingerprint"], since, item["occurred"], item["id"]))
    events, samples = set(), []
    weight = 0
    for event, client, occurred, uid in rows:
        if event in events:
            continue
        grant = records.active(db, who, client)
        if (not grant or grant["since"] > occurred
                or not records.permitted(db, who, grant, event=uid)):
            continue
        events.add(event)
        # The paired clients may report the same turn with different envelope IDs.
        # A same-second sample or cross-device copy in the clock-skew window adds no vote.
        if any(t == occurred or (client != c and abs(t - occurred) <= 120) for c, t in samples):
            continue
        samples.append((client, occurred))
        # Older observations are weaker. Never lower the three-turn floor.
        weight += 1 if item["occurred"] - occurred <= 30 * 86400 else .5
        if weight >= 3:
            return True
    return False


def decision(db, store, item, embedding):
    """A proposed change carries an exact revision lock for later review or commit."""
    actor = records.as_actor(item)
    who = records.identity(actor)
    pref = records.settings(db, who)
    op = item["op"]
    trusted = item["origin"] == "user" and item["channel"] in ("codex", "hermes")
    # Rejection scrubs the text but retains the scoped fingerprint. Only
    # deliberate owner actions can reopen an identical rejected inference.
    if op not in ("remember", "forget", "correct") and db.execute("""
            SELECT 1 FROM learn_events WHERE project=? AND owner=? AND fingerprint=?
            AND origin=? AND status='rejected' LIMIT 1""",
            (*who, item["fingerprint"], item["origin"])).fetchone():
        return "ignored", "本人已拒绝相同内容"
    duplicate = db.execute("""SELECT 1 FROM learn_events WHERE project=? AND owner=? AND id<>?
        AND status='pending' AND fingerprint=? AND op=? AND origin=?
        AND (?=0 OR channel IN ('codex','hermes')) LIMIT 1""",
        (*who, item["id"], item["fingerprint"], op, item["origin"], trusted)).fetchone()
    if duplicate:
        return "ignored", "相同内容已记录"
    # Text can veto a checkout, but cannot confer a branch or select a scope.
    branch = records.branch_of(item)
    if (branch is None or not branch and item["kind"] in ("decision", "event")
            and project_evidence.branch_of(item) != ""):
        item.update(conflict=1, action="ignore")
        return "pending", "分支不明确，请在对应分支重新说明"
    if op == "correct" and not item["subject"]:
        item.update(conflict=1, action="ignore")
        return "pending", "未能唯一定位待修改的记忆，请核对原文"
    exact, related, uncertain = look_up(db, store, item, embedding)
    if exact and op != "forget":
        if (trusted and op in ("confirm", "remember") and len(exact) == 1
                and exact[0]["kind"] == item["kind"] and not _earlier(item, exact[0])):
            row = exact[0]
            # A matching line inside a compound note does not corroborate
            # the other lines. Never count a fragment as whole-note proof.
            scalar = _single_value(item["subject"], item["body"])
            if (_statement(row["body"]) == _statement(item["body"]) or
                    (scalar and row["slot"] == item["subject"]
                     and scalar == _single_value(item["subject"], row["body"]))):
                item["_support"] = row["id"], row["revision"]
        return "ignored", "相同内容已记录"
    if len(automatic.slot_values(item["subject"], item["body"])) > 1:
        item.update(conflict=1, action="ignore")
        return "pending", "同一事项有多个不同值，请核对后重新说明"
    if not related and not exact and superseded(db, who, item):
        return "ignored", "已有较新的纠正或停用请求，未写回迟到的旧内容"
    if not related and not exact and _archived(db, who, item):
        if op != "remember":
            return "ignored", "相同内容已停用，未重新启用"
        item.update(conflict=1, action="ignore")
        return "pending", "相同内容已停用，请从历史版本手动恢复"
    if op == "repeat":
        if not trusted:
            return "ignored", "程序提交不计入本人习惯"
        if related or uncertain:
            return "ignored", "已有相关记录，重复行为不更改现有偏好"
        if not _repeated(db, who, item):
            return "ignored", "稳定性样本不足"
        item.update(confidence=.95, reason="至少三个独立时点重复表达的同一偏好")
    if op == "forget":
        related = exact + related
    target = related[0] if len(related) == 1 else None
    item["action"] = {"correct": "update", "extend": "merge", "forget": "retire"}.get(op, "add")
    conflict = len(related) > 1
    if target:
        if item["action"] == "add":
            item.update(action="update", reason="同一事项已有不同内容，请核对新旧说法")
            conflict = True
        item.update(note=target["id"], previous_revision=target["revision"])
        scalar = _single_value(item["subject"], target["body"])
        if op == "correct" and not (scalar and _single_value(item["subject"], item["body"])):
            conflict = True
            item["reason"] = "原记录有其他细节或新值不明确，需本人核对后替换"
        if item["prior_hint"] and scalar != _value(item["subject"], item["prior_hint"]):
            conflict = True
            item["reason"] = "所指原值与当前记录不一致"
        if _earlier(item, target):
            conflict = True
            item["reason"] = "离线事件早于现有版本，需人工核对"
        if not target["slot"] and item["action"] != "add":
            # Only a single unqualified legacy property with a verified old value
            # can be corrected without replacing other information or a manual edit.
            original = automatic.single_value(item["subject"], target["body"])
            if not (item["action"] == "update" and target["revision"] == 1
                    and original and original == ranking.normalize(item["prior_hint"])
                    and automatic.single_value(item["subject"], item["body"])
                    and key(target["title"]) == key(item["subject"])
                    and not json.loads(target["related"])):
                conflict = True
                item["reason"] = "原记忆由其他入口建立，需本人核对后修改"
        elif key(target["slot"] or "") != key(item["subject"]):
            conflict = True
            item["reason"] = "主体未完全对应，需本人核实"
        if item["action"] == "merge":
            before = target["body"]
            old = _merge_value(item["subject"], before)
            new = _merge_value(item["subject"], item["body"])
            if not old or not new or old != new:
                # Never offer a concatenation of two incompatible or unproven assertions.
                if old and new:
                    item.update(action="update", reason="补充内容与原值不同，请确认是否替换")
                else:
                    item.update(action="ignore", reason="无法确认补充内容与原值一致，请核对后重新说明")
                item["conflict"] = 1
                return "pending", item["reason"]
            if len(before) + len(item["body"]) >= 4000:
                return "ignored", "原记忆已达到长度上限，请手动拆分"
            item["body"] = before + "\n" + item["body"]
    elif related:
        item.update(reason="存在多个可能目标，需明确指出原记忆", action="ignore")
    elif (op == "correct" and not uncertain and item["confidence"] >= .95 and item["prior_hint"]
          and item["subject"] and _single_value(item["subject"], item["body"])):
        # The old device may still be offline. Only the expressly stated new
        # value may be approved, never an invented previous revision.
        conflict = True
        item.update(action="add", reason="未找到旧值。请核对更正后的内容是否应作为新记忆")
    elif item["action"] != "add":
        conflict = True
        item.update(action="ignore", reason="未能唯一定位待修改的记忆，请核对原文")
    elif uncertain:
        conflict = True
        item.update(reason="找到语义相近的记忆，需确认是否另存")
    if target and evolution.auto_locked(db, who, target["id"], target["revision"]):
        conflict = True
        item["reason"] = "原记忆已锁定或属于核心身份，需本人核对"
    item["conflict"] = int(conflict)
    if conflict:
        return "pending", item["reason"]
    if not trusted or op == "propose":
        return "pending", "程序或助手提供的线索，需要本人审核"
    if pref["policy"] == "review" and op != "remember":
        return "pending", "当前策略要求本人审核"
    if op != "remember" and item["confidence"] < pref["threshold"]:
        return "pending", "未达到当前自动生效门槛"
    return "apply", item["reason"]


def _write(db, store, item, data, previous, action):
    actor = records.as_actor(item)
    who = records.identity(actor)
    if not _same_branch(item, data) or previous and not _same_branch(item, previous):
        stale()
    if previous:
        related = [i for i in json.loads(previous["related"]) if i in store.visible(db, actor)]
        data.update(id=previous["id"], revision=previous["revision"], related=related)
    data["scope"] = "private"
    # The revision event carries the original client and action. Neither is a grant.
    actor["learning_action"] = action
    stored = store.save(actor, data, transaction=db)
    db.execute("INSERT INTO learn_history VALUES(?,?,?,?,?,?,?,?)", (
        *who, item["id"], stamp(), action, stored["id"], previous["revision"] if previous else 0,
        stored["revision"],
    ))
    return stored


def apply(db, store, item, *, reviewed=False):
    who = item["project"], item["owner"]
    action = item["action"]
    if action not in OUTCOMES or not item["body"] or not records.safe(item["evidence"]):
        stale()
    before = source(db, who, item["note"], item["previous_revision"])
    if action != "add":
        if not reviewed and evolution.auto_locked(db, who, item["note"], item["previous_revision"]):
            stale("原记忆需要本人核对。")
        if (not can_change(db, who, item, before)
                or evolution.hints(db, records.as_actor(item)).get(before["id"], 1) <= 0):
            stale()
    elif not can_create(db, who, item):
        stale("当前已存在相同记忆或同一事项的新版本。")
    if action == "retire":
        data = dict(title=before["title"], body=before["body"], status="archived", kind=before["kind"])
    else:
        data = dict(title=before["title"] if before else item["title"], body=item["body"],
                    kind=before["kind"] if before else item["kind"], status="active")
    if not automatic.may_inject(dict(data, client=item["label"]), None):
        stale()
    stored = _write(db, store, item, data, before, action)
    item.update(note=stored["id"], revision=stored["revision"], applied_revision=stored["revision"],
                status=OUTCOMES[action])


def finish(db, item):
    db.execute("""UPDATE learn_events SET status=:status,action=:action,title=:title,body=:body,
        reason=:reason,note=:note,revision=:revision,previous_revision=:previous_revision,
        applied_revision=:applied_revision,conflict=:conflict,confidence=:confidence,
        updated=:now,model=:model,prior_hint='',failure=:failure WHERE id=:id""",
        {**item, "now": stamp()})


def reversal(db, who, item, live, restore):
    if (not restore and item["status"] not in WRITTEN) or (restore and item["status"] != "undone"):
        return None
    if not live or live["revision"] != item["revision"]:
        return None
    revision = item["applied_revision"] if restore else item["previous_revision"]
    old = version(db, who, item["note"], revision) if revision else live
    if not _same_branch(item, old, live):
        return None
    if (revision and old["status"] == "active"
            and not _available(db, who, item, old["body"], live["id"])):
        return None
    return old


def reverse(db, store, item, restore):
    who = item["project"], item["owner"]
    live = source(db, who, item["note"], item["revision"], archived=True)
    old = reversal(db, who, item, live, restore)
    if not old:
        stale()
    data = dict(title=old["title"], body=old["body"], kind=old["kind"],
                status=old["status"] if restore or item["previous_revision"] else "archived")
    action = "restore" if restore else "undo"
    stored = _write(db, store, item, data, live, action)
    item.update(revision=stored["revision"], status="restored" if restore else "undone")
    finish(db, item)


def restorable(db, who, row, live):
    """A manual edit, new protection, or a missing revision breaks this chain."""
    rev = row["applied_revision"]
    if not live or not rev or rev >= live["revision"] or row["action"] == "retire":
        return None
    if live["status"] == "active" and live["body"] == row["body"]:
        return None
    count = db.execute("""SELECT COUNT(*) FROM learn_history WHERE project=? AND owner=?
        AND note=? AND revision BETWEEN ? AND ?""", (*who, row["note"], rev, live["revision"])).fetchone()[0]
    if count != live["revision"] - rev + 1:
        return None
    old = version(db, who, row["note"], rev)
    if (not _same_branch(row, old, live) or old["status"] != "active" or old["body"] != row["body"]
            or not _available(db, who, row, old["body"], live["id"])):
        return None
    return old


def restore_version(db, store, item, expected):
    """Copy a verified earlier version forward. The restoration itself can be undone."""
    who = item["project"], item["owner"]
    live = source(db, who, item["note"], expected, archived=True)
    old = restorable(db, who, item, live)
    if not old or not records.safe(item["evidence"]):
        stale()
    before = live["revision"]
    now = int(time.time())
    uid = new_id()
    item.update(id=uid, event=digest(uid), occurred=now, received=now, created=stamp(),
                action="update", reason=f"本人恢复第 {old['revision']} 版，沿用原始证据",
                status="restored", previous_revision=before, failure="", conflict=0,
                model="rules", attempts=0, due=0, title=old["title"], kind=old["kind"])
    stored = _write(db, store, item, dict(title=old["title"], body=old["body"], kind=old["kind"],
                                        status="active"), live, "restore_version")
    item.update(revision=stored["revision"], applied_revision=stored["revision"], updated=stamp())
    # item is a row from learn_events, never an input dictionary.
    columns = [r[1] for r in db.execute("PRAGMA table_info(learn_events)")]
    db.execute("INSERT INTO learn_events VALUES(" + ",".join("?" for _ in columns) + ")",
               tuple(item[k] for k in columns))
