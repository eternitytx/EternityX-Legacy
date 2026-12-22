"""Read-only content and provenance gate for private receipt review.

Never authorizes a model, a share, or an active memory. The caller binds the
actual model and rechecks this complete result immediately before applying it.
"""
import json
import re

from adapters.recall import draft_context


def _safe_field(value):
    from agent_tools import local_only

    return draft_context.private_reviewable(value) and not local_only(value)


def safe(row):
    """Check unabridged fields for disclosure, independent of memory value."""
    from agent_tools import local_only

    title, body = row["title"], row["body"]
    if not _safe_field(title) or not _safe_field(body):
        return False
    # Metadata is never sent, but a restriction there still applies. Repeat the
    # check over the joined fields so a split refusal cannot disappear.
    label = row["client"] if "client" in row.keys() else ""
    if not isinstance(label, str):
        return False
    return (not local_only(label) and _safe_field(title + " " + body)
            and _safe_field(title + body))


# A writer may append a statement that the proposal grants no *change of
# permissions*. This is not a user instruction. Recognize only a complete
# non-grant clause with multiple administrative objects, never free text.
# No such transformation is permitted on the actual user turns.
_NO_AUTHORITY = re.compile(
    r"(?<=[。，,；;])\s*(?:不涉及|不代表授权|不构成授权|不授权(?:更改|调整|变更|修改))"
    r"(?:(?:账号|账户|用户|角色|个人|团队|成员)?(?:身份|权限|角色|访问范围|发布范围))"
    r"(?:(?:、|与|和|或|及)(?:身份|权限|角色|访问范围|发布范围))*"
    r"(?:、|与|和|或|及)(?:对外|自动)?共享(?:授权|权限|范围)?(?:调整|变更|修改)?[。.]?\s*$"
)


def summary_safe(note):
    """Only for a verified, delegated receipt. Never alters the model input."""
    from agent_tools import local_only

    if safe(note):
        return True
    body = note["body"]
    clean = _NO_AUTHORITY.sub("此提议不授予任何操作权限。", body)
    return (clean != body and not local_only(body) and not local_only(note["title"] + body)
            and safe(dict(note, body=clean)))


def _project_allowed(db, who, note, topic, turns, archived):
    import managed_evidence
    from ranking import normalize

    if managed_evidence.has_brief(db, who, note, draft=note['status'] != 'active', archived=archived):
        return False
    # A source turn can mention a second project not named in the summary.
    # A global licence cannot override a project's own grant or exclusion.
    fields = ["".join(normalize(x).split()) for x in
              (topic, *(t["text"] for t in turns), *(t.get("question", "") for t in turns))]
    if note["status"] == "active":
        fields.extend("".join(normalize(note[k]).split()) for k in ("title", "body"))
    for (name,) in db.execute("SELECT topic FROM project_briefs WHERE project=? AND owner=?", who):
        if any("".join(normalize(name).split()) in value for value in fields):
            return False
    return True


def prepare(db, who, queue, row, turns=None):
    """Return (state, current note, anonymized model data, user-facing reason).

    On every retry, both the live source grant and the original ordered source
    hashes must still match. Only the trusted operator can supply this receipt.
    """
    import agent_policy
    import daily_full
    import draft_review

    stale = ("stale", None, None, "授权、设备或来源版本已变化，请重新核对。")
    if (not row["token"] or row["token"] != draft_review.token(db, who)
            or not daily_full.access(db, who, queue)):
        return stale
    try:
        proof = json.loads(row["proof"])
    except (TypeError, ValueError):
        proof = None
    missing = "缺少完整且可校验的用户上下文，需重新核对获准的来源。"
    if (not isinstance(proof, dict)
            or not all(isinstance(proof.get(k), str) for k in ("id", "event", "digest", "workspace", "topic"))
            or not re.fullmatch("[a-f0-9]{16}", proof["workspace"])
            or not re.fullmatch(r"[\w .-]{0,36}", proof["topic"])):
        return "insufficient", None, None, missing
    if ((row["project"], row["owner"]) != who or row["note"] != proof["id"]):
        return stale
    delegated = draft_review.delegated(db, who, queue)
    archived = proof.get("archive") in (2, 3, 4)
    if "continuation" in proof and not delegated:
        return stale
    if "archive" in proof and (not archived or not delegated):
        return stale
    n = draft_review.current(db, who, proof)
    if not n:
        return stale
    if db.execute("""SELECT 1 FROM memory_events e WHERE e.note=? AND e.revision=1 AND
          (EXISTS(SELECT 1 FROM memory_revoked WHERE client=e.client) OR
           EXISTS(SELECT 1 FROM memory_learning_fence WHERE client=e.client AND max_seq>=e.seq))""",
          (n["id"],)).fetchone():
        return stale
    try:
        agent_policy.ensure_allowed(db, who, [n])
    except PermissionError:
        return "boundary", n, None, "这条记忆已设为仅本地，不能发送给审核模型。"
    topic = proof["topic"]
    check = summary_safe if delegated and proof.get("evidence") == "verified" else safe
    if not check(n) or (topic and not _safe_field(topic)):
        return "boundary", n, None, "摘要或主题未通过私人审核的外发检查，原记录保留。"
    if proof.get("evidence") == "restricted":
        return "boundary", n, None, "原始消息含隐私或使用限制，未发送上下文。"
    if proof.get("evidence") == "oversize":
        return "insufficient", n, None, "上下文超出该授权的单次范围，保留原记录等待完整核验。"
    if not draft_context.validate(proof, turns, delegated=delegated):
        return "insufficient", n, None, missing
    if not _project_allowed(db, who, n, topic, turns, archived):
        return "boundary", n, None, "来源涉及独立的项目限制，请按项目授权核对。"

    sessions, context = {}, []
    for turn in turns:
        text = turn["text"]
        if not _safe_field(text):
            return "boundary", n, None, "用户上下文未通过外发检查，原记录保留。"
        item = dict(conversation=sessions.setdefault(turn["thread"], len(sessions) + 1),
                    at=turn["at"], user=text)
        if "isolated_hash" in turn:
            item["isolated"] = True
            if "question" in turn:
                question = turn["question"]
                if not _safe_field(question) or not _safe_field(question + " " + text):
                    return "boundary", n, None, "问题含有未获准外发的信息。"
                item["assistant_question"] = question
        context.append(item)
    # Never send source or workspace hashes, account labels, paths or job IDs.
    data = dict(title=n["title"], requirement=n["body"], verified_messages=len(context),
                user_context=context, topic=topic)
    if any(t.get("isolated") for t in context):
        data["local_isolation"] = ("仅 user 为本人表达。assistant_question 只供理解回答，不能独立作证。"
                                   "〔本地隔离〕标记省略处，不得推断或拼接。依据不足时要求补证。")
    return "ready", n, data, ""
