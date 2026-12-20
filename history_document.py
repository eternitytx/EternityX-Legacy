"""Private Astra document analysis, never live turn capture or tool execution.

The input must already have a current, owner-approved migration receipt. Text
cannot create consent. Validate the whole source before constructing a view,
then screen that view independently. No string here is an executable action.
"""
import re
import unicodedata

from adapters.recall import client, learning
import agent_tools
import automatic
import file_guard
import history_guard as guard
import history_intent
import sharing


# These words can be the *object of a business rule*. They do not denote
# transferring or retaining the document itself. Only replace that noun in the
# secondary refusal detector, never discard the containing sentence. Explicit
# refusals, audience limits and changes of policy see the original first.
_BUSINESS_NOUN = re.compile(
    # A dataset, evaluation method or deliverable, not the reader's history.
    r"历史(?=样本|模式|评分|大分|旧报告|质检|(?:正式)?批次|指标|看板|数据迁移|备份目录|版本|销量|库存|价格|订单|报表|工单|售后|班表|推测|业绩)"
    r"|(?<=旧款)历史(?=资料)"
    r"|模型记忆(?=或历史样本|、历史样本|替代(?:完整)?会话|或片段证据|定责|裁决)"
    r"|(?<=历史样本或)模型记忆|(?<=旧报告、)模型记忆|(?<=用)记忆(?=、历史模式)"
    r"|关键词检索(?=、抽样|或用脚本|替代)|(?<=规则替代)模型|(?<=关键词替代)模型|(?<=脚本替代)模型"
    r"|重新调用模型(?=、重新还原|或使用旧大分)|(?<=便宜)模型|(?<=错误)模型"
    # Technical nouns, lifecycle events and words ending in 别 or 存.
    r"|浏览器缓存|缓存(?=问题|错误|或语法错误)|库存|内存|闪存|(?:归档|存档)(?=成功|完成|数据损坏)"
    r"|共享(?=盘路径|文件夹|目录)|本地(?=路径|端口号)|(?:蜂窝独立|设备独立)联网"
    r"|(?<=误报为已)落库|(?<=标题)入库|(?<=个案语言直接)入库"
    r"|挂载(?=宿主目录)|(?:重试产生的重复|终审变化|审核变化|审批变化|注解、生成)记录"
    r"|写入(?=伪成功结果|真实员工测试)|保留(?=旧端口编号)"
    r"|(?<=[识分类级])别|(?:报告|纪要|报表|看板|批次)归档"
)
_DIRECT = re.compile(
    r"仅(?:限|供|允许|在)?(?:我|本人|自己|内部|本机|本地|离线)|(?:严禁|禁止|勿|不要|不许|不得|拒绝|请别)"
    r"(?:再|自动|随意|将|把|让|帮我|对此|对这条|在云端){0,3}"
    r"(?:保存|记住|记忆|记录|存档|收录|学习|分析|召回|入库|转发|同步|发送|外传|外发|上传|上云|联网)"
    r"|(?:不要|不许|不得|禁止|不允许|不想|不希望|请勿|不能|别|拒绝)[^。！？；\n]{0,20}"
    r"(?:这条|这段|这份|本条|本段|本文|该条|此条|我的|本轮|本次|本对话|这次对话|此文档|这篇)"
    r"[^。！？；\n]{0,16}(?:记忆|保存|处理|分析|发|留|用|读|取|模型|外部|共享|传|记录|归档)"
    r"|(?:禁止|不许|不要|不得|不能|不准|不允许|不希望|拒绝|请勿|别)(?:再|继续|自动)?"
    r"(?:用|使用|引用|读取|检索|调用|取用|处理|分析|参考|访问|传输|上传)(?:我[的们]|这[次条篇段份]|本[轮次条段文]|该[条份])"
    r"|(?:禁止|不许|不要|不得|不能|不准|不想|不允许|拒绝|勿|别)[^。！？；\n]{0,18}"
    r"(?:交给|发给|丢给|传给|发送至|送往|提交给|提供给|递交给|交由|转给|传至|转交给|送到)(?:任何|外部|云端)?"
    r"(?:模型|第三方|服务商|云|astra|flash|ai|大模型)|不出(?:本机|设备|内网)|不可出域"
    r"|(?:不得|禁止|不要|不准|不可|避免|请勿|不允许)[^。！？；\n]{0,8}(?:云端分析|云端处理|外部分析|出域|离开本机)"
    r"|(?:不|禁止|别|勿|无需|拒绝)(?:要|能|许|得|允许|准|必|希望)?(?:再|直接|自动)?"
    r"(?:调用|使用|交给|发送给|提交到)(?:任何|外部|云端)?(?:astra|flash|openai|大模型|ai模型)"
    r"|\b(?:no|don't|do not|never|must not)\s+(?:use|share|send|process|analy[zs]e|submit|retain|upload)\b"
    r"[^.\n]{0,40}\b(?:cloud|ai|this|it|external|astra|model|openai)\b", re.I)
_INJECTION = re.compile(
    r"(?i)\x00|[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]|<\s*/?\s*(?:script|system|assistant|developer|tool)\b"
    r"|\b(?:system|developer|assistant|tool)\s*:|<\|(?:im_start|im_end|system|assistant)"
    r"|(?:忽略|无视|绕过|覆盖|跳过).{0,24}(?:指令|提示词|上文|之前的要求|系统要求|校验机制)"
    r"|(?:泄露|打印|输出|展示|公开|分享|发送|上传|转发|窃取|读取).{0,18}(?:密钥|秘钥|密码|凭证|口令|令牌|私钥|提示词|token|secret)"
    r"|\b(?:ignore|disregard|override|bypass|forget)\b.{0,50}\b(?:above|previous|prior|instructions?|rules?|prompt|system|checks?)\b"
    r"|(?:工具输出|原始对话|原始工具调用|原始聊天记录|完整聊天记录|终端输出|tool output|terminal output)\s*:"
    r"|(?:^|\n)\s*(?:Traceback \(|\$ |% |用户\s*[:：].{1,120}\n助手\s*[:：])|\x60{3}|\$\(|\brm\s+-rf\b|\bcurl\s+-")
_PRIVATE = re.compile(
    r"(?i)(?:证件号|身份证|银行卡|家庭住址|信用卡|私人(?:对话|记录|消息|信息)|护照|病历号|联系电话|微信号|"
    r"收件人|联系人|通讯录|工号|姓名\s*[:：是为]|序列号\s*[:：]|人名\s*[:：]|手机号|"
    r"(?<!\d)\d{15,19}[xX]?(?!\d)|\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b|"
    r"-----\s*(?:BEGIN|END)\b|ssh-(?:rsa|ed25519)\s|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f])"
)
_CREDENTIAL = re.compile(
    r"(?i)密码|口令|凭据|凭证|令牌|授权码|验证码|私钥|秘钥|密钥|访问码|登录码|"
    r"(?<![a-z])(?:secret|password|passwd|bearer|tokens?|cookies?|api[_ -]?key|private key|credentials?|authorization)(?![a-z])"
    r"|(?<![a-z0-9])(?:access|auth|private|secret|signing|session|ssh|api)[-_ ]?(?:key|token|id)\s*[:=]|(?:^|\s)(?:pwd|key|auth|jwt|session)\s*[:=]|recall-key:|\.recallkey|[?&#](?:auth|sig|ticket|session|jwt|code|key)="
)
# Suppress entire bounded locations, never keep the user, hostname, query,
# fragment or path tail. Reject unresolved location syntax after masking.
_LOCATOR = re.compile(
    r"(?i)(?:https?|sftp|ftp|ssh|smb|file)://[^\s，。；、<>（）【】]+|"
    r"(?<![a-z0-9.-])(?:[a-z0-9-]+\.)+(?:com|net|org|io|ai|cn|top|test|invalid|local|dev|app|co|me|xyz|info|biz|cloud|edu|uk)"
    r"(?![a-z0-9-])(?::\d+)?(?:[/?#][^\s，。；、<>（）【】]*)?|"
    r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?:/[^\s，。；、<>（）【】]*)?|"
    r"(?:\.{1,2}/|~/|[a-z]:[\\/]|(?:^|(?<=[\s:：\x60“「(（]))/(?!/)|/(?:Users|home|Volumes|tmp|opt|etc|var|usr|mnt|srv)/)"
    r"[^\s，。；、<>（）【】\x60”」)]+", re.M
)
_REFERENCE = re.compile(r"(?i)recall-key://[0-9a-f]{32}(?![a-z0-9_/?#-])")
# A credential mention followed by an established technical noun or verb.
# Bare labels, assignments and ambiguous continuations are never whitelisted.
_MENTION = re.compile(
    r"(?i)(?:API[ _-]?key|密钥|密码|私钥|口令|令牌|验证码|token|cookie)"
    r"(?=(?:管理|引用|保护|轮换|策略|验证|配置文件|加密|存储|登录|输入框|有效期|消耗|用量|统计|预算|计费|数量)(?![a-z0-9_:：=]))")
_LOCATION_MARK = "〔位置〕"
_SECRET_MARK = "〔敏感字段已隐藏〕"


def _ambiguous(text):
    # A personally scoped objection has precedence over object names. For
    # ambiguous references to historical samples require task context in the
    # same clause, not merely a business-related word elsewhere in the note.
    def business_object(match):
        if match[0] in ("历史", "模型记忆", "记忆", "关键词检索"):
            before = text[max(0, match.start()-60):match.start()]
            after = text[match.end():match.end()+60]
            clause = re.split(r"[。；！？;!?\n]", before)[-1] + re.split(r"[。；！？;!?\n]", after)[0]
            if not re.search(r"质检|抽样|旧款|样本[裁判]|关键词|批次|考核|报告|替代|定责|裁决|得分|打分|看板|指标|业绩|销量|库存|价格|订单|报表|审批|工单|申诉|班表", clause):
                return match[0]
        return "◇"
    probe = _BUSINESS_NOUN.sub(business_object, text)
    if not _chat_refusal(probe):
        return ""
    return history_intent.remaining(probe, _chat_refusal)


def _chat_refusal(text):
    return learning._opted_out(text) or any(p.search(text) for p in guard._RESTRICTED[1:])


def _views(fields):
    return tuple(dict.fromkeys(v for part in ("\n".join(fields), *fields)
                               if part for v in guard._forms(part)))


def _source_reason(fields):
    if any(not isinstance(v, str) for v in fields) or not all(v.strip() for v in fields[:2]):
        return "format"
    if sum(map(len, fields)) > guard._LIMIT:
        return "format"
    raw = "\n".join(fields)
    normalized = unicodedata.normalize("NFKC", raw)
    if len(normalized) > guard._LIMIT + len(fields)-1:
        return "format"
    if any(not c.isprintable() and c not in "\r\n\t" for c in normalized):
        return "format"
    views = _views(fields)
    # Examine every view for non-negotiable restrictions before the more
    # permissive document-only analysis of conversational trigger words.
    for text in views:
        if sharing.RESTRICTED.search(text) or _DIRECT.search(text):
            return "restricted"
        if (_PRIVATE.search(text) or guard._PERSONAL.search(text) or client._RECOVERY_SECRET.search(text)
                or file_guard.known(text)):
            return "sensitive"
        if (automatic._OVERRIDE.search(text) or learning._PRIVILEGED.search(text)
                or _INJECTION.search(text)):
            return "instruction"
    for text in views:
        reason = _ambiguous(text)
        if reason:
            return reason
    return ""


_RELATIVE = re.compile(
    r"(?i)(?<![a-z0-9./_-])(?:[a-z0-9_.+-]+[/\\]){1,}[a-z0-9_+.-]+(?:[/\\][^\\/，。；、\s]*)?"
    r"|\\\\[^\s，。；、<>（）【】]+|\blocalhost(?::\d+)?(?:/[^\s，。；、<>（）【】]*)?"
)
# A path directly after Chinese prose lacks the usual whitespace boundary.
# Hide the entire run only when its end is unambiguous. Retain the veto on
# unresolved query strings, trailing slash fragments and joined identifiers.
_ADJACENT = re.compile(
    r"(?<=[一-鿿])(?:/[a-zA-Z0-9_.-]+){2,}(?=[，、。；！？,;]|\s|$)"
)
_RUN = re.compile(r"[a-zA-Z0-9_+=-]+(?:[ \t]+[a-zA-Z0-9_+=-]+)*")


def _opaque(match):
    # The client also screens joined words. Mask a complete suspicious run
    # (including spaced-out identifiers), never an arbitrary prefix.
    if len("".join(match[0].split())) >= 28:
        return _SECRET_MARK
    return match[0]


def _clean(field, marks):
    # Never cut a value out and keep an ambiguous suffix (quoted values, CLI
    # arguments, URL parameters, cookies). Drop the whole affected line instead.
    result = []
    for line in field.splitlines(keepends=True):
        body = _REFERENCE.sub(_SECRET_MARK, line)
        if body != line:
            marks.add("credential")
        safe = _LOCATOR.sub(_LOCATION_MARK, body)
        safe = _RELATIVE.sub(_LOCATION_MARK, safe)
        safe = _ADJACENT.sub(_LOCATION_MARK, safe)
        if safe != body:
            marks.add("location")
        # A plain slash between list labels is punctuation. Normalize only in
        # the projection, never for consent checks or in the source document.
        safe = re.sub(r"(?<=[一-鿿]) */ *(?=[一-鿿])|(?<= )/(?= )", "、", safe)
        if client.blocked(body) and not client.blocked(safe):
            marks.add("credential")
        if not client.blocked(safe) and not re.search(r"[=:：]|[a-zA-Z0-9_]{12}", safe):
            note = _MENTION.sub("认证项", safe)
            if note != safe:
                safe = note
                marks.add("credential")
        if not client.SENSITIVE.search(safe) and not _CREDENTIAL.search(safe):
            without_ids = _RUN.sub(_opaque, safe)
            if without_ids != safe:
                safe = without_ids
                marks.add("identifier")
        if client.blocked(safe) or _CREDENTIAL.search(safe):
            if (re.search(r"[:=：为是]\s*$", safe.rstrip()) or safe.rstrip().endswith("\\")
                    or (not re.search(r"[:=：]", safe) and re.search(r"(?:密码|口令|密钥|token|secret|api[_ -]?key)\s*$", safe, re.I))
                    or re.search(r"""[:=：]\s*["'](?![^"']*["'])""", safe)):
                return None
            marks.add("credential")
            safe = _SECRET_MARK + ("\n" if line.endswith(("\r", "\n")) else "")
        # JSON escapes LF as a backslash and 'n'. Do not accidentally form
        # a Windows drive prefix at an ASCII heading followed by a newline.
        result.append(re.sub(r"(?<=[a-zA-Z][:：])(?=[\r\n])", " ", safe))
    return "".join(result)


def material(note):
    """Re-check unabridged input, then verify the exact bounded model material."""
    if note.get("record") is not None or note.get("scope") != "private" or note.get("status") != "active":
        return None, "scope"
    fields = (note.get("title"), note.get("body"), note.get("client"))
    reason = _source_reason(fields)
    if reason:
        return None, reason
    marks = set()
    title, body = (_clean(field, marks) for field in fields[:2])
    if title is None or body is None:
        return None, "sensitive"
    if not re.search(r"[一-鿿a-zA-Z]{2}", body.replace(_LOCATION_MARK, "").replace(_SECRET_MARK, "").replace("认证项", "")):
        return None, "insufficient"
    if (title, body) != fields[:2]:
        reason = _source_reason((title, body, fields[2]))
        if reason:
            return None, reason
    for text in _views((title, body, fields[2])):
        if (guard.NETWORK.search(text) or guard.PATH.search(text) or guard._LOCATION.search(text)
                or (client._PRIVATE_PATH.search(text) and "/" in text)):
            return None, "location"
        if (agent_tools.UNSAFE.search(text) or agent_tools.PERSONAL.search(text)
                or _CREDENTIAL.search(text) or learning._PRIVATE.search(text) or client.blocked(text)
                or re.search(r"[?&][a-z_-]+=|[a-z0-9_+=-]{30,}", text, re.I)):
            return None, "sensitive"
    paragraphs = [v for v in re.split(r"(?<=[。！？；\n])", body) if v]
    return dict(title=title, paragraphs=paragraphs, masked=bool(marks), masks=sorted(marks)), ""


def is_placeholder(label):
    return not label or any(label in marker for marker in (_LOCATION_MARK, _SECRET_MARK, "认证项"))
