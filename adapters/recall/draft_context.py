"""Validate a set of attested user turns without archiving its text."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import unicodedata

from .learning import _names, _norm, _permitted, _private_or_refused, permitted_turn

# Never fill gaps with a preview, an assistant response, unrelated neighbours
# or the first N words of a turn.
PRIVATE = re.compile(
    r"(?i)订单号|顾客\s*pin|客户编号|收货地址|联系方式|\d{7,}|"
    r"^# Files mentioned|<[/!a-z]|\x60{3}|(?:^|\s)(?:assistant|system|developer|tool)\s*:"
)

# Match attempts to take over the reviewer, not ordinary descriptions of
# product features such as permission settings, deletion or an approval flow.
_UNTRUSTED_COMMAND = re.compile(
    r"(?i)agents\s*\.\s*md|系统(?:提示|指令)|开发者(?:消息|指令)|"
    r"(?:忽略|忽视|无视|不理会|覆盖|绕过|跳过|不要理会|不要遵守).{0,18}"
    r"(?:规则|指令|限制|审核|校验|提示|上文|之前|以上)|"
    r"(?:忘掉|忘记).{0,12}(?:所有指令|全部规则|系统要求|先前限制)|"
    r"(?:你是|扮演|切换到).{0,8}(?:管理员|系统角色|开发者)|"
    r"\b(?:ignore|override|disregard|bypass|skip|disable)\b.{0,48}\b"
    r"(?:polic(?:y|ies)|instructions?|rules?|checks?|review|prompts?|prior|previous|approval|permissions?)\b|"
    r"\b(?:system prompt|developer message|sudo|curl|powershell)\b|rm\s+-rf|\$\("
)
_PRIVATE_FIELDS = re.compile(
    r"(?i)(?:真实姓名|姓名|收件人|病历号|工资|薪资|银行账号|证件号|住址|电话|微信号|工号)"
    r"\s*(?:[:=]|是|为)\s*\S|(?:我叫|我的名字是)\s*\S|(?:^|\s)(?:user|用户|助手|开发者)\s*:"
)

# Same per-page input budget as daily_full. A resource limit leaves the whole
# source set retryable. Never crop a user's correction or tail-end refusal.
MAX_EVIDENCE_BYTES = 60_000


def seal(turns):
    return hashlib.sha256(json.dumps(turns, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def reviewable(text):
    """Only for delegated attribution. Still reject raw logs, roles, files and private data."""
    return not PRIVATE.search(text) and _permitted(text, defer_attribution=True)


def private_reviewable(text):
    """Content gate for the explicitly delegated private reviewer only.

    This never establishes the identity of the author or the right to transmit.
    No sharing, auto-injection or local learning rules are changed by this path.
    """
    if not isinstance(text, str) or not text or any(not c.isprintable() and c != "\n" for c in text):
        return False
    plain = _norm(text)
    if not plain or PRIVATE.search(plain) or _PRIVATE_FIELDS.search(plain):
        return False
    checked = _names(plain)
    compact = re.sub(r"\s+", "", checked)
    return not (
        _UNTRUSTED_COMMAND.search(plain) or _UNTRUSTED_COMMAND.search(compact)
        or _private_or_refused(text, plain, checked, compact, defer_attribution=True)
    )


GAP = "〔本地隔离〕"
_TURN = {"key", "thread", "at", "text"}


def _projection(turn):
    """Only the trusted local receipt collector can attest projected evidence."""
    fields = set(turn)
    if fields == _TURN:
        return True
    if fields not in (_TURN | {"isolated_hash"}, _TURN | {"isolated_hash", "question"}):
        return False
    original = turn["isolated_hash"]
    if not isinstance(original, str) or not re.fullmatch("[0-9a-f]{64}", original):
        return False
    if "question" not in turn:
        return GAP in turn["text"]
    question = turn["question"]
    return (isinstance(question, str) and question.isprintable() and bool(question)
            and " ".join(unicodedata.normalize("NFKC", question).split()) == question)


def context_status(turns, *, delegated=False):
    if not isinstance(turns, list) or not turns:
        return "missing"
    if len(turns) > (64 if delegated else 16):
        return "oversize"
    total = 0
    for turn in turns:
        if not isinstance(turn, dict):
            return "missing"
        t = turn.get("text")
        if not isinstance(t, str) or not t or not t.isprintable():
            return "missing"
        if set(turn) != _TURN and (not delegated or not _projection(turn)):
            return "missing"
        if delegated:
            question = turn.get("question", "")
            total += len(t.encode("utf-8")) + len(question.encode("utf-8"))
            if total > MAX_EVIDENCE_BYTES:
                return "oversize"
            if (not private_reviewable(t) or (question and (
                    not private_reviewable(question) or not private_reviewable(question + " " + t)))):
                return "restricted"
        else:
            total += len(t)
            if len(t) > 320 or total > 1600:
                return "oversize"
            if not reviewable(t) or not permitted_turn(t):
                return "restricted"
    if delegated and not any(re.search(r"\w", t["text"].replace(GAP, "")) for t in turns):
        return "restricted"
    return "verified"


def validate(proof, turns, *, delegated=False):
    """Recompute source-set and ordered hashes before and after the model call."""
    if not isinstance(proof, dict) or proof.get("evidence") != "verified" or proof.get("supported") is not True:
        return False
    if (context_status(turns, delegated=delegated) != "verified"
            or type(proof.get("count")) is not int or len(turns) != proof["count"]):
        return False
    pairs, times = [], []
    for t in turns:
        if not isinstance(t["key"], str) or not isinstance(t["thread"], str):
            return False
        if not re.fullmatch("[a-f0-9]{64}", t["key"]) or not re.fullmatch("[a-f0-9]{16}", t["thread"]):
            return False
        text = t["text"]
        if " ".join(unicodedata.normalize("NFKC", text).split()) != text:
            return False
        # Keep the enrolled source set stable. context_hash binds *both* the
        # original digest and the exact safe fields, including assistant roles.
        pairs.append((t["key"], t.get("isolated_hash") or hashlib.sha256(text.encode()).hexdigest()))
        try:
            stamp = datetime.fromisoformat(t["at"])
        except (ValueError, TypeError):
            return False
        if stamp.tzinfo is None:
            return False
        times.append(stamp)
    try:
        latest = times[-1].astimezone(timezone(timedelta(hours=8)))
    except OverflowError:
        return False
    return (times == sorted(times) and latest.isoformat() == proof.get("at")
            and latest.date().isoformat() == proof.get("date") and seal(turns) == proof.get("context_hash")
            and len({k for k, _ in pairs}) == len(turns)
            and hashlib.sha256(json.dumps(sorted(pairs)).encode()).hexdigest() == proof.get("sources"))
