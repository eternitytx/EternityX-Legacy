"""Validate a set of attested user turns without archiving its text."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import unicodedata

from .learning import _permitted, permitted_turn

# Never fill gaps with a preview, an assistant response, unrelated neighbours
# or the first N words of a turn.
PRIVATE = re.compile(
    r"(?i)订单号|顾客\s*pin|客户编号|收货地址|联系方式|\d{7,}|"
    r"^# Files mentioned|<[/!a-z]|\x60{3}|(?:^|\s)(?:assistant|system|developer|tool)\s*:"
)


def seal(turns):
    return hashlib.sha256(json.dumps(turns, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def reviewable(text):
    """Only for delegated attribution. Still reject raw logs, roles, files and private data."""
    return not PRIVATE.search(text) and _permitted(text, defer_attribution=True)


def context_status(turns, *, delegated=False):
    if not isinstance(turns, list) or not turns:
        return "missing"
    if len(turns) > 16:
        return "oversize"
    total = 0
    for turn in turns:
        if not isinstance(turn, dict) or set(turn) != {"key", "thread", "at", "text"}:
            return "missing"
        t = turn["text"]
        if not isinstance(t, str) or not t or not t.isprintable():
            return "missing"
        total += len(t)
        if len(t) > 320 or total > 1600:
            return "oversize"
        if not reviewable(t) or (not delegated and not permitted_turn(t)):
            return "restricted"
    return "verified"


def validate(proof, turns, *, delegated=False):
    """Recompute source-set and ordered hashes before and after the model call."""
    if context_status(turns, delegated=delegated) != "verified" or proof.get("evidence") != "verified":
        return False
    if len(turns) != proof["count"] or seal(turns) != proof.get("context_hash"):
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
        pairs.append((t["key"], hashlib.sha256(text.encode()).hexdigest()))
        try:
            stamp = datetime.fromisoformat(t["at"])
        except (ValueError, TypeError):
            return False
        if stamp.tzinfo is None:
            return False
        times.append(stamp)
    latest = times[-1].astimezone(timezone(timedelta(hours=8)))
    return (times == sorted(times) and latest.isoformat() == proof["at"]
            and latest.date().isoformat() == proof["date"]
            and len({k for k, _ in pairs}) == len(turns)
            and hashlib.sha256(json.dumps(sorted(pairs)).encode()).hexdigest() == proof["sources"])
