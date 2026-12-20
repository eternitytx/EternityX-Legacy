"""Whole-source veto before extracting ANY historical theme material.

An empty result only allows further review. The caller must independently
check the exact grant, revision, exclusions and policy at each use.
"""

import re
import unicodedata

import agent_routing
import agent_tools
import automatic
from adapters.recall import learning
from adapters.recall.client import _RECOVERY_SECRET
from atlas import CREDENTIAL, NETWORK, PATH

_LIMIT = 8192
_RESTRICTED = (agent_tools.RESTRICTED, learning._REFUSAL, learning._MIXED_REFUSAL,
               learning._LOCAL_BOUNDARY, learning._NO_TRANSFER)
_LOCATION = re.compile(
    r"(?i)://|(?:^|[^\w])www\.|[a-z0-9-]+\.(?:com|net|org|io|ai|cn|top|test|invalid|local|dev|app|co|me|xyz|info|biz|cloud)(?![a-z0-9-])"
    r"|[a-z]:/|(?:^|[^\w])\.{1,2}[/\\]|[/\\][\w.-]+[/\\]|(?:^|[\s:（(「【])[/\\][\w.-]+"
)
_PERSONAL = re.compile(
    r"@|(?:姓名|住址|收件人|联系人|联系方式|微信号|电话|工号|病历号|账号|帐号)\s*[:：是为]\s*\S"
    r"|(?<!\d)1[3-9]\d[- ]?\d{4}[- ]?\d{4}(?!\d)"
)


def _forms(raw, normal=None):
    # Add views, never replace the original or strip quotes/markup. Keep a
    # spaced view for English word boundaries and a joined one for split text.
    if normal is None:
        normal = unicodedata.normalize("NFKC", raw)
    return tuple(dict.fromkeys((raw, normal, re.sub(r"\s+", " ", normal),
                                re.sub(r"\s+", "", normal))))


def veto(note):
    if not isinstance(note, dict):
        return "format"
    record = note.get("record")
    if record is None:
        record = {}
    if not isinstance(record, dict) or record.keys() - {"topic", "stage", "evidence", "branch", "certainty"}:
        return "format"
    fields = (note.get("title"), note.get("body"), note.get("client"), *record.values())
    if (any(not isinstance(s, str) for s in fields)
            or sum(map(len, fields)) > _LIMIT or not (fields[0].strip() or fields[1].strip())):
        return "format"

    raw = "\n".join(fields)
    normal = unicodedata.normalize("NFKC", raw)
    if any(not c.isprintable() and c not in "\r\n\t" for c in normal):
        return "instruction" if agent_routing._DANGER.search(raw) else "format"
    if len(normal) > _LIMIT + len(fields) - 1:
        return "format"

    forms = _forms(raw, normal)
    # Check field boundaries too: a refusal ending at the end of a title
    # must not lose its end anchor when followed by the body.
    views = tuple(dict.fromkeys((*forms, *(v for field in fields if field for v in _forms(field)))))
    for text in views:
        if _RECOVERY_SECRET.search(text):
            return "sensitive"
        if learning._opted_out(text) or any(rule.search(text) for rule in _RESTRICTED):
            return "restricted"
    for text in views:
        if _PERSONAL.search(text) or CREDENTIAL.search(text) or agent_tools.UNSAFE.search(text):
            return "sensitive"
        if NETWORK.search(text) or PATH.search(text) or _LOCATION.search(text):
            return "location"
        if (automatic._OVERRIDE.search(text.casefold()) or learning._PRIVILEGED.search(text)
                or agent_routing._DANGER.search(text)):
            return "instruction"
        if (agent_tools.PERSONAL.search(text) or learning._PRIVATE.search(text)
                or learning.blocked(text)):
            return "sensitive"
    # Include the shared guarded-key check on uncut data, even for fields
    # that will never be present in the derived classification material.
    if any(agent_tools.protected(text) for text in forms):
        return "sensitive"
    return ""
