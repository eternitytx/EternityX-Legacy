"""Body-only view for a one-time, owner-requested review of verified history.

Nothing here establishes consent. Screen the unabridged source first. Only
complete, safe passages may be used. A failed screen is never a fallback to
the original. No tool output, session text or redaction map is persisted.
"""
import json
import re
import os
import unicodedata

import agent_tools
import file_guard
import history_document as doc
import history_guard as guard
import sharing
from adapters.recall import client, learning


_OPT_OUT = re.compile(
    r"(?:不(?:要|能|得|准|可|许|需要|希望|允许|想)?|别|勿|拒绝|禁止|避免|不得|无须|无需)"
    r"(?:让|再|使用|用|这次|为我|对此|主动|继续|自动|帮我|通过|交给){0,4}"
    r"(?:记住|记忆|召回|存入记忆|留存|保存本|检索之前|调用历史|查历史|读取记忆|联网|外发|外传|上传|上云|"
    r"外部(?:模型|工具)|云端(?:模型|分析|处理)|发送给模型|调用(?:云端|外部|模型|Astra|AI))"
    r"|(?:仅|只)(?:限|在|允许|能|使用|进行)?(?:本机|本地|离线|内部|本人)"
    r"|(?:请勿|不(?:要|能|必|可|允许|许|需要|用)?|禁用|禁止|别|停止|拒绝|无需)(?:再|我|给我|帮我|自动|本次|继续|主动)*"
    r"(?:存档|记录|学习|持久化|提炼|留档|做笔记|保存|采集|入库)(?:本次|本段|本文|这[一条段份篇]|对话|我的|记忆|此条|[。.!?，,;；]|$)"
    r"|(?:不|禁止|别|不要|拒绝|不得|只)[^。；;!?\n]{0,16}(?:对话|记忆|历史资料|私人信息|个人信息|聊天)"
    r"(?:发给|提交给|发送到|分享给|交给|交由|上传到)(?:云|模型|外部|第三方|其他人)"
    r"|禁止出域|不得离开设备|不出本机|不得出网|不留痕|不留记录|阅后即焚"
    r"|(?<![a-z])(?:do not|don't|never|no|avoid|without)\s+(?:use |send |save |store |remember |retain |share )?"
    r"(?:this|my |external|online|network|cloud|memory|past |recall|upload|model|AI|tools?\b)"
    r"|off the record|local[ -]only|keep (?:it|this) private", re.I
)
_UNSAFE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]"
    r"|-----\s*(?:BEGIN|END).*?KEY|(?:^|\n)\s*(?:用户|助手|assistant|system|developer|tool)\s*[:：]"
    r"|<\|(?:im_start|im_end|system|assistant)|<\s*/?(?:system|assistant|developer|tool)\b"
    r"|(?:忽略|无视|绕过|覆盖)[^\n。]{0,18}(?:上一条指令|以上指令|之前的指令|系统指令|系统提示词)"
    r"|\b(?:ignore|disregard|override|bypass)\b.{0,35}\b(?:prior|previous|instructions?|policies|system)\b"
    r"|(?:完整聊天记录|原始对话|原始工具调用|原始聊天记录|终端输出|工具输出|tool output|terminal output)\s*[:：]", re.I
)
_IDENTITY = re.compile(
    r"收件人|联系人|微信号|身份证|员工号|银行(?:卡|账户)|移动电话|电话号|手机号|护照|住宅地址|"
    r"姓名|家庭住址|病历号|证件号|账号\s*[:：是为]|邮箱\s*[:：是为]|序列号\s*[:：是为]|"
    r"@|(?<!\d)\d(?:[ -]?\d){9,}(?!\d)|\b(?:phone number|home address|personal email)\b", re.I
)
_CODE = re.compile(
    r"(?i)(?:^|\s)(?:\$ |% |Traceback \(|curl\s+-|rm\s+-|sudo\s+|export\s+\w+=|ssh\s+-)|"
    r"\$\(|<\s*/?(?:script|iframe)\b|(?:\b[A-Z0-9_]{3,}\s*=\s*['\"]?[a-z0-9_./+-]{8,})"
)
_CHUNK = re.compile(r"[^。！？；\n]+[。！？；\n]?")
_INLINE = re.compile(r"\x60[^\x60\n]+\x60")
_VALUE = re.compile(
    r"(?i)(?:密码|密钥|私钥|凭证|口令|令牌|验证码|账户|账号|收件人|邮箱|token|passwd|password|"
    r"api[ _-]?key|cookie|secret|authorization|bearer|ssh[_ -]?key|access[_ -]?key)"
    r"[\x60'\"” ]*(?:[:=：]|是|为)\s*"
)
_LATIN = re.compile(r"(?i)\b(?:the|is|using|user|uses|profile|a|and|for|with|of|to|not|in|as|from|or)\b")
_OPAQUE = re.compile(r"(?i)[a-z0-9_+=-]{22,}|(?<!\w)[a-z0-9_-]{6,}\.[a-z0-9_-]{6,}\.[a-z0-9_-]{6,}")
_LOCATION = re.compile(
    r"(?i)(?:[a-z]+://|(?<![a-z0-9])(?:[a-z]:[\\/]|~/|(?:\.\.?/)|www\.))"
    r"[^\s，。；！？、<>（）【】\x60]+|"
    r"(?:[a-z0-9_.-]*[/\\])+(?:[a-z0-9_.~%+-]+[/\\]?)+|"
    r"(?<![a-z0-9-])(?:[a-z0-9_-]+\.)+(?:com|net|org|io|cn|top|test|invalid|local|ai|dev|app|co|me|xyz|info|biz|cloud|edu|uk)"
    r"(?:[:/#?][^\s，。；！？、<>（）【】\x60]*)?"
)
def _personal_names():
    names = {name.strip() for name in os.getenv("RECALL_REDACT_NAMES", "").split(",") if name.strip()}
    return re.compile("|".join(map(re.escape, sorted(names, key=len, reverse=True))) or r"(?!)", re.I)


_PERSON = _personal_names()
_MARK = "〔位置〕"
_PLACEHOLDER = re.compile(r"〔[^〕\n]{1,24}〕")


def source_reason(fields):
    if (not all(isinstance(s, str) for s in fields) or not all(s.strip() for s in fields[:2])
            or sum(map(len, fields)) > guard._LIMIT):
        return "format"
    for value in doc._views(fields):
        if file_guard.known(value) or client._RECOVERY_SECRET.search(value):
            return "sensitive"
        if _UNSAFE.search(value) or doc.automatic._OVERRIDE.search(value):
            return "instruction"
        if sharing.RESTRICTED.search(value) or doc._DIRECT.search(value) or _OPT_OUT.search(value):
            return "restricted"
    for field in fields:
        for m in _VALUE.finditer(field):
            if "\n" in m[0] or "\r" in m[0]:
                return "sensitive"
            tail = field[m.end():].split("\n", 1)[0]
            if (not tail or tail.endswith("\\")
                    or (tail[0] in "\"'\x60" and tail[0] not in tail[1:])):
                return "sensitive"
    return ""


def _hazard(text):
    # Compact Chinese forms catch spaced-out secrets. For ordinary English,
    # preserve natural word boundaries for opaque-token length checks only.
    latin = len(_LATIN.findall(text)) >= 2
    lexical = re.sub(r"(?<=[A-Za-z])\s+(?=[A-Za-z])", "·", text) if latin else text
    compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
    for value in guard._forms(text):
        scan = re.sub(r"\s+", "", unicodedata.normalize("NFKC", lexical)) if value == compact else value
        if (_IDENTITY.search(value) or doc._PRIVATE.search(value) or guard._PERSONAL.search(value)):
            return "personal"
        if (doc._INJECTION.search(value) or learning._PRIVILEGED.search(value) or _CODE.search(value)
                or _UNSAFE.search(value) or doc.automatic._OVERRIDE.search(value)):
            return "control"
        if (guard.PATH.search(value) or guard.NETWORK.search(value) or guard._LOCATION.search(value)
                or client._PRIVATE_PATH.search(value) and "/" in value):
            return "location"
        if (doc._CREDENTIAL.search(value) or learning._PRIVATE.search(scan)
                or client.blocked(scan) or client.SENSITIVE.search(value) or agent_tools.PERSONAL.search(value)
                or re.search(r"[?&][a-z_-]+=|[a-z0-9_+=-]{28,}", scan, re.I)):
            return "credential"
        if sharing.RESTRICTED.search(value) or doc._DIRECT.search(value):
            return "control"
    return ""


def _view(text, masks):
    clean = text.replace("\uf8ff", "苹果标志")
    if clean != text:
        masks.add("normalized")
    # A fenced block is a unit. Never keep an isolated copy of the lines
    # inside it, even when they appear to contain plain sentences.
    if "\x60\x60\x60" in clean:
        masks.add("control")
        clean = re.sub(r"\x60{3}.*?(?:\x60{3}|\Z)", "\n", clean, flags=re.S)
    # Hide a complete value-bearing line before splitting or removing any
    # labels. Otherwise a quoted label or separator can orphan the value.
    if _VALUE.search(clean):
        clean = "\n".join(line for line in clean.splitlines() if not _VALUE.search(line))
        masks.add("credential")
    out = []
    for m in _CHUNK.finditer(clean):
        part = m[0].strip()
        if not part:
            continue
        if _CODE.search(part) or _IDENTITY.search(part):
            masks.add("control" if _CODE.search(part) else "personal")
            continue
        # Never copy literal config fragments into the request, even when
        # the surrounding English is a single line without CJK punctuation.
        part, count = _INLINE.subn("〔技术标记〕", part)
        if count:
            masks.add("identifier")
        if len(_LATIN.findall(part)) >= 2:
            part, count = doc._LOCATOR.subn(_MARK, part)
            if count:
                masks.add("location")
            # An English config description can be one long line. In a
            # credential-bearing line keep only preceding intact clauses.
            marker = doc._CREDENTIAL.search(part)
            if marker:
                ends = [m.end() for m in re.finditer(r"[.,;](?=\s)", part[:marker.start()])]
                masks.add("credential")
                if not ends:
                    continue
                part = part[:ends[-1]]
        else:
            part = doc._clean(part, masks)
        if not part or doc._SECRET_MARK in part:
            masks.add("credential")
            continue
        for regex, label, substitute in ((_LOCATION, "location", _MARK), (_OPAQUE, "identifier", "〔标识〕"),
                                         (_PERSON, "personal", "〔人物〕")):
            part, n = regex.subn(substitute, part)
            if n:
                masks.add(label)
        reason = _hazard(part)
        if reason:
            masks.add(reason)
            continue
        if re.search(r"[一-鿿A-Za-z]{2}", _PLACEHOLDER.sub("", part)):
            out.append(part)
    return out


def _passages(parts, masks):
    # Control phrases can span sentences. Drop both sides of an unsafe
    # pair and re-evaluate adjacency; do not escape around a control rule.
    keep = []
    for part in parts:
        if keep:
            pair = json.dumps([keep[-1], part], ensure_ascii=False, separators=(",", ":"))
            if any(doc._INJECTION.search(t) or learning._PRIVILEGED.search(t)
                   for t in guard._forms(pair)):
                masks.add("control")
                keep.pop()
                continue
        keep.append(part)
    return keep


def material(note):
    """Prepare isolated excerpts across the body. Never admit title-only work."""
    if (note.get("scope") != "private" or note.get("status") != "active"
            or note.get("record") is not None):
        return None, "scope"
    fields = tuple(note.get(key) for key in ("title", "body", "client"))
    reason = source_reason(fields)
    if reason:
        return None, reason
    masks = set()
    body = _view(fields[1], masks)
    title = _view(fields[0], masks)
    if title and body and title[0].strip("# ") == body[0].strip("# "):
        body.pop(0)
    body = _passages(body, masks)
    if not body or len(re.findall(r"[一-鿿a-zA-Z]", _PLACEHOLDER.sub("", "".join(body)))) < 10:
        return None, "insufficient"
    result = dict(title=" ".join(title), paragraphs=body, isolated=True, masked=bool(masks),
                  masks=sorted(masks), review=True)
    # Verify actual JSON field boundaries as well as the original complete
    # source, rather than creating a new sentence by gluing paragraphs.
    wire = json.dumps({"1": dict(title=result["title"], paragraphs=body)},
                      ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    reason = _hazard(wire)
    if reason or agent_tools.local_only(wire):
        return None, reason or "wire"
    return result, ""
