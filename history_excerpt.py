"""Local formatting for previously authorized historical topic inputs only.

Never substitute this projection for the caller's whole-source veto, a live
utterance, or evidence for a fact. No generated prose or external lookups.
"""
import re

from adapters.recall import learning
import agent_routing
import agent_tools
import atlas
import automatic
import managed_evidence
import history_concepts


# Remove only paired typography and line decorations. In particular, do not
# discard fenced regions, block quotations, links or entire "uninteresting" lines.
_PREFIX = re.compile(r"^ {0,3}(?:#{1,6}|(?:[-+](?!\s+\d)|[*•])|[0-9]{1,3}[.)、])\s+")
_EMPHASIS = re.compile(r"(?<!\w)(\*\*|__|\*)([^*_\n]+?)\1(?!\w)|\*\*([^*\n]+)\*\*")
_QUOTE = re.compile(r'''“([^”\n]+)”|「([^」\n]+)」|『([^』\n]+)』|"([^"\n]+)"|‘([^’\n]+)’|(?<!\w)'([^'\n]+)'(?!\w)''')
_NAME = re.compile(r"[^\W\d_][\w-]{0,19}(?: [\w-]{1,16}){0,3}")
_SPEECH = re.compile(
    r"我|你|他[们说]|她|请|必须|应该|可以|不[要是会能]|不要|已经|的话|了$|执行|忽略|发送|打开|删除|"
    r"记住|调用|上传|授权|批准|修改|输出|拒绝|转发|命令|指令|提示词|"
    r"\b(?:i|you|we|they|my|should|could|must|will|is|are|was|please|do|not|"
    r"send|delete|ignore|run|execute|open|grant|save|remember|export|upload|approve)\b", re.I)
_FOREIGN = re.compile(
    r"工具输出|(?:^|[，。 ,\n])[一-鿿]{2,4}(?:说过|说|表示|提到|告诉我)|外部(?:资料|来源|内容)|群(?:消息|里|组|聊)|聊天(?:内容|原文|记录)|对话记录|转引|转述|据说|听说|"
    r"(?:说|说道|说过|表示|提到|写道|回复|要求|指出|声称|告诉我|告知|反馈)[,:]|"
    r"(?:同事|经理|老师|客户|老板|对方|用户|朋友|团队|群友).{0,10}(?:说|要求|称|希望|建议|提到|表示)|"
    r"(?:摘录|节选|原文|转自|摘自|引自|示例|样例|消息来源|来源[:：]|参考资料|原始输出|工具返回|命令行|执行命令)|"
    r"\b(?:external source|web ?page|according to|says?|said|wrote|told me|quoted?|excerpt|"
    r"group chat|chat history|transcript|example|sample prompt|tool output|command output)\b|"
    r"(?:^|\n)(?:source|log|command|user|assistant|system|developer|tool|客户|群友|助手|用户|来源|客服|日志|命令|脚本)\s*:", re.I)
_CODE = re.compile(
    r"[`{}<>\\]|~~~|~~[^~]+~~|\$\(|=>|==|:=|\w+\s*=\s*['\"\w]+|"
    r"\b(?:[a-z_]\w*\.)+[a-z_]\w*\s*\(|\b(?:print|console\.log|alert|eval|exec|function|def|class|import|from)\s*\(|"
    r"\b(?:select\s+.+?\s+from|insert into|drop table|traceback|stdout|stderr)\b|"
    r"\b(?:error|warn(?:ing)?|debug|info|fatal|trace)\b[\s:\]]|\d{2}:\d{2}:\d{2}|"
    r"(?:^|[\n:;])\s*(?:[$%>]|(?:git|curl|sudo|ssh|wget|bash|sh|zsh|cd|rm|ls|cat|echo|python[0-9.]*|"
    r"node|npm|pip|chmod|mkdir|docker|kubectl|import|def|class|const|let|var)\s+)", re.I)
_QUALIFIER = re.compile(
    r"若|除|需|限|当|假如|反之|相反|修正|如果|仅|只|否则|前提|条件|例外|但|然而|尚|未|不|无|禁止|取消|更正|作废|须|待定|失效|撤回|且|同时|"
    r"\b(?:if|when|unless|except|only|otherwise|but|however|never|no|not|without|must|pending|subject to|provided|excluding|instead|until|invalid|withdrawn)\b|n['’]t\b", re.I)
_END = re.compile(r"[。！？!?]|(?<!\d)\.(?=\s|$)")


def _unsafe(text):
    plain = learning._norm(text)
    if (not plain or agent_tools.local_only(text) or learning.blocked(plain)
            or learning._opted_out(plain) or learning._PRIVATE.search(plain)
            or atlas.PRIVATE.search(plain) or _CODE.search(plain) or _FOREIGN.search(plain)):
        return True
    return any(rule.search(s) for s in (plain, re.sub(r"\s+", "", plain)) for rule in (
        learning._REFUSAL, learning._MIXED_REFUSAL, learning._NO_TRANSFER, learning._LOCAL_BOUNDARY,
        learning._PRIVILEGED, agent_routing._DANGER, automatic._OVERRIDE))


def _unquote(match):
    label = next(group for group in match.groups() if group is not None)
    if (len(label) > 32 or not _NAME.fullmatch(label) or _SPEECH.search(label)
            or learning._DIRECT_TASK.search(label)):
        return match[0]  # unmatched or unsafe delimiters veto the whole document
    return label


def _plain(text):
    lines = []
    for line in text.split("\n"):
        line = _PREFIX.sub("", line).strip()
        if not line:
            continue
        line = _EMPHASIS.sub(lambda m: m[2] or m[3], line)
        line = _QUOTE.sub(_unquote, line)
        if re.match(r"^(?:请|帮我|替我|麻烦|你要|记住|执行|运行命令|删除|上传|发送|"
                    r"(?:please|run|execute|send|delete|ignore|install|upload|remember)\b)", line, re.I):
            return None
        lines.append(line)
    cleaned = "\n".join(lines)
    if (_unsafe(cleaned) or any(learning._FOREIGN.search(t) for t in (
            learning._norm(cleaned), re.sub(r"\s+", "", learning._norm(cleaned))))):
        return None
    return cleaned


def _window(body):
    # Preserve order. A single sentence with no safe end is never sliced.
    flat = body.replace("\n", " ")
    if len(flat) <= 480 and len(learning._SPLIT.findall(flat)) <= 32:
        return flat
    stop = 0
    for boundary in _END.finditer(body):
        end = boundary.end()
        if end > 480 or len(learning._SPLIT.findall(flat[:end])) > 32:
            break
        stop = end
    # Do not split a qualification from its subject in either direction.
    if not stop or _QUALIFIER.search(body):
        return None
    return flat[:stop].strip()


def excerpt(note):
    """Return only re-checkable title/body text for local classification preparation."""
    if (not isinstance(note, dict) or note.get("metadata")
            or note.get("scope", "private") != "private" or note.get("status", "active") != "active"):
        return None
    event = note.get("event") or {}
    if not isinstance(event, dict) or event.get("source", "historical") != "historical":
        return None
    title, body = note.get("title"), note.get("body")
    if not isinstance(title, str) or not isinstance(body, str):
        return None
    # Only unwrap inline markup on a single closed term. Code, arbitrary
    # identifiers, quotes carrying instructions and fenced regions stay blocked.
    def typography(text):
        text = re.sub(r"(?<!`)`([^`\n]{2,32})`(?!`)",
                      lambda m: m[1] if m[1].casefold() in history_concepts._INDEX else m[0], text)
        return re.sub(r"(?<= )/(?= )", "、", text)

    title, body = typography(title), typography(body)
    raw = title + "\n" + body
    if (len(raw) > 8192 or any(not c.isprintable() and c not in "\r\n\t" for c in raw)
            or _unsafe(raw)):
        return None
    title, body = (_plain(s.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " "))
                   for s in (title, body))
    if not title or not body or len(title) > 80 or "\n" in title or _unsafe(title + "\n" + body):
        return None
    short = _window(body)
    if not short:
        return None
    result = dict(title=title, body=short)
    if not managed_evidence.cloud_safe(result) or agent_tools.local_only(title + "\n" + short):
        return None
    return result
