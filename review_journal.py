"""Scoped, content-free attempt journal. A missing receipt is not a rejection."""
import hashlib
import json
import re
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS astra_review_log(
 job TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL,
 lane TEXT NOT NULL, target TEXT NOT NULL, revision INTEGER NOT NULL,
 grant_hash TEXT NOT NULL, evidence TEXT NOT NULL, attempt INTEGER NOT NULL,
 state TEXT NOT NULL, outcome TEXT NOT NULL, reason TEXT NOT NULL, model TEXT NOT NULL,
 related_id TEXT NOT NULL, related_revision INTEGER NOT NULL, result_revision INTEGER NOT NULL,
 ready INTEGER NOT NULL, changed INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS astra_review_order
 ON astra_review_log(project,owner,lane,target,changed DESC);
CREATE TRIGGER IF NOT EXISTS astra_review_forget AFTER DELETE ON members BEGIN
 DELETE FROM astra_review_log WHERE project=OLD.project AND owner=OLD.user;
END;
"""

WAIT = {
    "evidence": "等待原设备提供经核验的本人表达，未按摘要作出结论。",
    "protected": "当前资料受隐私、用途或来源限制，保持原状且不外发。",
    "revoked": "来源、授权或修订已变化，当前结果未应用。",
    "unavailable": "审核服务或已选模型暂不可用，等待重新核验。",
    "budget": "本轮预算不足，等待预算恢复。",
    "invalid": "未获得可验证的模型结论，等待重新审核。",
    "interrupted": "审核中断，保留原记录和计费凭证，等待重新核验。",
    "uncertain": "模型请求可能已送达，保留原记录，核对用量后再恢复。",
    "conflict": "关联记录或证据已变化，须按最新修订重新判断。",
    "retry": "模型需要补充证据，保留原记录。",
    "running": "正在核对原始证据和当前记录。",
}
# Model selects a concrete ground. No free text from the model or a transcript is stored.
GROUNDS = {
    "explicit": "本人明确提出了有长期价值的要求，证据支持摘要限定。",
    "preference": "本人表达了稳定偏好，当前项目和适用范围明确。",
    "correction": "本人较新的明确决定修正了旧要求，保留原修订。",
    "extension": "与现有记忆属于同一主题，原话包含新的限定或补充。",
    "equivalent": "已有同义记忆，原始表达没有增加新的约束。",
    "temporary": "仅为本次操作或短期进度，未形成长期要求。",
    "contradicted": "摘要与本人最新明确表达相矛盾。",
    "unsupported": "原话不能支持摘要的关键事实或限定。",
    "attribution": "外部引文、助手建议或转述未获得本人确认。",
    "obsolete": "现有较新决定已覆盖这条旧要求。",
    "uncertain": "上下文不足以确定指代、范围或有效时间，需要补证。",
}


GAPS = {
    "absent": "全部已核验原话均未提及这项事实",
    "scope": "原话只适用于较小范围，未支持扩大到全部情形",
    "exception": "原话未取消既有例外或复核条件",
    "time": "原话未确认该时间、先后顺序或生效期限",
    "amount": "原话未给出该数量或阈值",
    "speaker": "引用或转述未得到本人确认",
    "intent": "原话只提出设想或询问，未确认最终决定",
    "implementation": "原话提出要求，未确认已经实施",
    "permission": "原话描述需求，未授予该项操作权限",
    "replacement": "原话未说明要取代之前的决定",
    "conflict": "这项主张与本人明确表达相矛盾",
    "referent": "需明确原话指代的具体对象或职责的适用时段",
    "owner": "原话未指定该负责人或归属",
}


def claims(body):
    # Split at punctuation only. Never allow the schema size to crop a tail
    # qualification or turn a long proposal into an unreviewable one.
    parts = re.split(r"(?<=[，,。！？；;!?\n])", body)
    parts = [s for s in parts if s.strip()]
    stride = max(1, (len(parts) + 191) // 192)
    return {f"C{i // stride + 1}": "".join(parts[i:i+stride]) for i in range(0, len(parts), stride)}


def rejection_reason(ref, key, source):
    where = "全部原话" if source == "U0" else "原话第" + source[1:] + "条"
    return f"摘要第{ref[1:]}分句（{where}），{GAPS[key]}。"


def _explained(db, who, uid, reason):
    # Resolve the approved pointer on read, never copy a clause into the
    # journal, usage ledger, activity feed or archived review history.
    match = re.match(r"摘要第([1-9][0-9]{0,2})分句", reason)
    if not match:
        return reason
    import file_guard
    import review_evidence
    from adapters.recall.drafts import safe
    note = db.execute("""SELECT title,body,client FROM notes WHERE project=? AND owner=? AND id=?
            AND scope='private' AND NOT EXISTS(SELECT 1 FROM agent_private WHERE note=notes.id)""",
            (*who, uid)).fetchone()
    if not note or file_guard.known(note["body"]) or not review_evidence.summary_safe(note):
        return reason
    parts = claims(note["body"])
    clause = parts.get("C" + match[1], "").strip().rstrip("，,。！？；;!?")
    # A status lookup must not become a reader for a whole archived body.
    if len(parts) == 1 and len(clause) <= 42:
        return reason
    if not clause or not safe(clause) or file_guard.known(clause) or not clause.isprintable():
        return reason
    excerpt = clause[:42] + ("…" if len(clause) > 42 else "")
    return match[0] + "「" + excerpt + "」" + reason[match.end():]


def pointers(vote):
    # Only bounded vocabulary and local ordinals. No model prose or quoted text.
    return "v1/" + json.dumps([vote["supported"], vote["gaps"]], separators=(",", ":"))


def partial(db, who, uid, revision):
    row = db.execute("""SELECT * FROM astra_review_log WHERE project=? AND owner=?
        AND lane='draft' AND target=? AND result_revision=? AND state='final'
        AND outcome='partial' AND grant_hash=? AND model<>'' ORDER BY changed DESC LIMIT 1""",
        (*who, uid, revision, epoch(db, who))).fetchone()
    return row


def _details(db, who, uid, row):
    import file_guard
    import review_clauses
    import review_evidence
    from adapters.recall.drafts import safe
    supported, gaps = json.loads(row["reason"][3:])
    saved = db.execute("""SELECT r.record FROM notes n JOIN revisions r ON n.id=r.note AND r.revision=1
        WHERE n.project=? AND n.owner=? AND n.id=? AND n.scope='private'
        AND NOT EXISTS(SELECT 1 FROM agent_private WHERE note=n.id)""", (*who, uid)).fetchone()
    parts = {}
    if saved:
        note = json.loads(saved[0])
        if not file_guard.known(note["body"]) and review_evidence.summary_safe(note):
            parts = review_clauses.claims(note["body"])
    accepted = [k[1:] + ("（部分）" if v.endswith("~") else "") for k, v in supported.items()]
    prefix = ("拒绝。" if row["outcome"] == "reject" else
              ("已采纳第" + "、".join(accepted) + "项。" if supported else "") + "待补证。")
    lines = []
    for ref, value in gaps.items():
        key, source = value.split(":")
        text = parts.get(ref, "").strip().rstrip("，,。！？；;!?")
        if supported.get(ref, "").endswith("~") and (pair := review_clauses.date_pair(parts.get(ref, ""))):
            text = pair[1].strip().rstrip("，,")
        excerpt = ""
        if (len(parts) > 1 and text and text.isprintable() and safe(text) and not file_guard.known(text)):
            limit = min(38, 110 // len(gaps))
            excerpt = "「" + text[:limit] + ("…" if len(text) > limit else "") + "」"
        where = "" if source == "U0" else "据原话" + source[1:] + "，"
        lines.append((ref[1:], excerpt, where, GAPS[key]))
    for quotes, sources in ((True, True), (True, False), (False, False)):
        info = prefix + "".join(f"第{i}项{q if quotes else ''}，{w if sources else ''}{g}。"
                                for i, q, w, g in lines)
        if len(info) <= 512 and safe(info):
            return info
    return "逐项审核结果请在私人审核记录中核对。"


def has(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='astra_review_log'").fetchone())


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":"),
                                     sort_keys=True).encode()).hexdigest()


def epoch(db, who):
    r = db.execute("""SELECT a.enabled_at,a.token FROM astra_delegation a
        JOIN draft_access d USING(project,owner,token)
        JOIN astra_daily_access g USING(project,owner,consent)
        WHERE a.project=? AND a.owner=?""", who).fetchone()
    return digest(tuple(r)) if r else ""


def last(db, who, uid, lane="draft"):
    if not has(db):
        return None
    return db.execute("""SELECT * FROM astra_review_log WHERE project=? AND owner=?
        AND lane=? AND target=? ORDER BY changed DESC,rowid DESC LIMIT 1""",
        (*who, lane, uid)).fetchone()


def due(db, who, uid, revision, lane="draft"):
    row = last(db, who, uid, lane)
    if not row:
        return True
    return (row["state"] in ("retry", "waiting") and row["revision"] == revision
            and row["ready"] <= time.time_ns() and row["grant_hash"] == epoch(db, who))


def start(db, who, uid, revision, job, *, lane="draft", evidence="", waiting=False):
    prior = last(db, who, uid, lane)
    attempt = (prior["attempt"] if prior else 0) + int(not waiting)
    when = time.time_ns()
    state, code = ("waiting", "evidence") if waiting else ("running", "running")
    db.execute("""INSERT INTO astra_review_log
        (job,project,owner,lane,target,revision,grant_hash,evidence,attempt,
         state,outcome,reason,model,related_id,related_revision,result_revision,ready,changed)
        VALUES(?,?,?,?,?,?,?,?,?,?,'',?,'','',0,?,0,?)""",
        (job, *who, lane, uid, revision, epoch(db, who), evidence, attempt,
         state, WAIT[code], revision, when))


def finish(db, job, code, *, model="", result=None, ground="", reason=""):
    row = db.execute("SELECT * FROM astra_review_log WHERE job=? AND state='running'", (job,)).fetchone()
    if not row:
        return False
    result = result or {}
    now = time.time_ns()
    if result:
        state, reason, ready = "final", reason if code in ("reject", "partial") and reason else GROUNDS[ground], 0
    elif code in ("protected", "revoked"):
        state, reason, ready = "blocked", WAIT[code], 0
    elif code in ("uncertain", "interrupted"):
        state, reason, ready = "reconcile", WAIT[code], 0
    else:
        # Never spin on empty credit or reuse a charge. The next authorized
        # source delivery will bring fresh context, not a stored conversation.
        delay = max(1800 if code == "budget" else 0, min(21600, 60 * 2**min(row["attempt"]-1, 9)))
        state, ready = "retry", now + delay * 10**9
        if code != "retry" or not reason.startswith("v1/"):
            reason = WAIT[code]
    db.execute("""UPDATE astra_review_log SET state=?,outcome=?,reason=?,model=?,
        related_id=?,related_revision=?,result_revision=?,ready=?,changed=? WHERE job=?""",
        (state, code, reason, model, result.get("related_id", ""), result.get("related_revision", 0),
         result.get("revision", row["revision"]), ready, now, job))
    return True


def recover(db):
    for job, in db.execute("SELECT job FROM astra_review_log WHERE state='running'").fetchall():
        finish(db, job, "interrupted")


def reconcile(db, who, job, *, confirmed):
    """Private operator only, after reconciling the specific uncertain request.

    Keep the original usage reservation. Never alter a newer attempt or replay
    a grant from a prior epoch. A new attempt still needs an authorized source.
    """
    if not db.in_transaction or confirmed is not True:
        raise PermissionError("需要逐项核对原请求")
    row = db.execute("""SELECT j.* FROM astra_review_log j JOIN agent_ledger l
        USING(project,owner,job) WHERE j.project=? AND j.owner=? AND j.job=?
        AND l.provider='astra' AND l.status IN ('interrupted','error','invalid')
        AND j.state='reconcile'""", (*who, job)).fetchone()
    if (not row or row["grant_hash"] != epoch(db, who)
            or last(db, who, row["target"], row["lane"])["job"] != job):
        return False
    db.execute("UPDATE astra_review_log SET state='retry',ready=0 WHERE job=?", (job,))
    return True


def summary_submission(body, idem):
    """Legacy summary-only writer fingerprint. Diagnostic only, never proof."""
    import unicodedata
    canonical = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", body).casefold()).strip().rstrip("。.!！")
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    return idem == hashlib.sha256(("cloud-v1-" + digest).encode()).hexdigest()


def status(db, who, uid):
    note = db.execute("""SELECT status,revision,body,idem FROM notes
        WHERE project=? AND owner=? AND id=? AND scope='private'""", (*who, uid)).fetchone()
    if not note:
        return None
    row = last(db, who, uid)
    if row and row["result_revision"] == note["revision"]:
        state = row["state"]
        linked = row["related_id"]
        if linked and not db.execute("""SELECT 1 FROM notes WHERE project=? AND owner=?
               AND id=? AND scope='private' AND status='active' AND revision=?""",
               (*who, linked, row["related_revision"])).fetchone():
            linked = ""
        if state == "final":
            public = ("merged" if row["outcome"] in ("merge", "supplement", "duplicate")
                      else note["status"])
        else:
            public = "failed" if state in ("retry", "blocked", "reconcile") else "pending"
        reason = row["reason"]
        if reason.startswith("v1/"):
            if row["outcome"] == "retry":
                public = "pending"
            reason = _details(db, who, uid, row)
        elif row["outcome"] == "evidence" or (state == "waiting" and not row["outcome"]):
            reason = ("摘要直写有提交回执，未附可核验的本人原话。需本人明确确认内容或提供原话及出处。"
                      if summary_submission(note["body"], note["idem"]) else
                      "缺少与这条草稿对应的原始回执及本人原话。需核对提交账号、项目、对话时间和原文，确认要求及适用范围。")
        elif state == "final" and row["outcome"] == "reject":
            reason = _explained(db, who, uid, reason)
        if note["status"] == "active" and state != "final":
            previous = partial(db, who, uid, note["revision"])
            if previous:
                return dict(state="active", outcome="partial", model=previous["model"],
                            reason=reason if row["reason"].startswith("v1/") else
                            (_details(db, who, uid, previous) + " " + reason)[:512],
                            related_id="", retryable=state in ("waiting", "retry"))
        return dict(state=public, outcome=row["outcome"], reason=reason,
                    model=row["model"], related_id=linked, retryable=row["outcome"] == "partial" or state in ("retry", "waiting"))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='draft_checks'").fetchone():
        result = db.execute("""SELECT d.state,l.model AS requested,s.returned_model FROM draft_checks d
            LEFT JOIN agent_ledger l ON l.job=d.job AND l.project=d.project AND l.owner=d.owner
            LEFT JOIN agent_dispatch s ON s.job=d.job AND s.provider=l.provider
            WHERE d.project=? AND d.owner=? AND d.note=?""", (*who, uid)).fetchone()
        if result and note["status"] == "draft":
            retry = result["state"] in ("failed", "insufficient", "budget")
            return dict(state="failed" if retry else "pending", outcome=result["state"],
                        reason=WAIT.get({"failed":"invalid","insufficient":"evidence",
                                         "boundary":"protected","stale":"revoked"}.get(
                                             result["state"], result["state"]), ""),
                        model=result["returned_model"] or "", related_id="", retryable=retry)
    return None


def record_step(db, who, job, index, step, actual, bindings=None):
    """A closed receipt in its own lane, stripped with other review data."""
    seals = {k: digest(bindings[k]) for k in step["result"] if bindings and k in bindings}
    meta = json.dumps([step["focus"], step["goal"], step["result"], seals], separators=(",", ":"))
    inserted = db.execute("""INSERT INTO astra_review_log
        SELECT ?,project,owner,'investigation',target,revision,grant_hash,evidence,?,
        'observed',?,?,?,'',0,result_revision,0,? FROM astra_review_log
        WHERE project=? AND owner=? AND job=? AND lane='draft' AND state='running'""",
        (f"{job}-plan{index}", index, step["tool"], meta, actual, time.time_ns(), *who, job))
    if inserted.rowcount != 1:
        raise ValueError("审核任务已过期")


def trace(db, who, uid):
    row = last(db, who, uid)
    if not row:
        return []
    steps = []
    for index in range(1, 4):
        rec = db.execute("""SELECT outcome,reason FROM astra_review_log WHERE project=? AND owner=?
                AND target=? AND job=? AND lane='investigation' AND grant_hash=? AND evidence=?
                AND state='observed'""", (*who, uid, f"{row['job']}-plan{index}",
                                         row["grant_hash"], row["evidence"])).fetchone()
        if not rec:
            break
        focus, _, results = json.loads(rec["reason"])[:3]
        steps.append(dict(tool=rec["outcome"], focus=focus, count=len(results)))
    if steps and row["state"] == "final":
        steps.append(dict(tool="verified", focus="", count=1))
    return steps
