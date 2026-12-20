"""A narrow, local-only exception for standalone technical locations."""

import re
import unicodedata

import agent_tools as tools
from adapters.recall.client import _readable


# Only prefixes already denied by tools.sensitive on the original cloud input.
_LOCATION = re.compile(r"(?i)https?://|/(?:Users|home)/|[a-z]:\\Users\\")
_STATEMENT = re.compile(
    r"(?i)(?:(?:本地|项目|构建|技术|参考|相关|日志|附件|文档|仓库|文件|资料|设备|工作|源码|备份|原文|详情)*"
    r"(?:路径|目录|网址|链接|地址|位置|站点|页面|官网|说明)?"
    r"(?:保存于|保存在|存放在|存于|位于|参见|详见|见|为|是|在)?"
    r"|(?:local |project |reference |docs? )?(?:path|directory|url|link|docs?|source|reference))"
    r"[ \t]*[:：]?[ \t]*"
    r"(?P<location>https?://(?:[a-z0-9-]+\.)+[a-z]{2,24}(?:/[a-z0-9._~/-]*)?"
    r"|/(?:Users|home)/[\w.-]+/[\w./-]+|[a-z]:\\Users\\[\w.-]+\\[\w.\\-]+)\Z"
)
_HARD = re.compile(
    r"(?i)@|secret|password|passwd|credential|token|bearer|api[ _-]?key|private[ _-]?key|"
    r"sessionid|cookie|signature|\.env\b|\.ssh\b|id_rsa|"
    r"保密|秘密|敏感|隐私|内部|外发|外传|分享限制|不得分享|禁止分享|不允许|禁止上传|禁止发送|"
    r"我是|我叫|本人叫|身份|姓名|真名|实名|名字|联系人|联系方式|联系我|电话|手机号|座机|号码|个人信息|个人资料|"
    r"地址是|住在|出生|生日|医保|社保|车牌|定位|经纬度|QQ号|微信|邮箱|邮件地址|住址|家庭地址|"
    r"收件人|收货地址|工号|学号|护照|证件|账号|帐号|账户|开户|银行卡|验证码|口令|凭据|凭证|"
    r"pii|confidential|local only|do not (?:share|upload)|personally identifiable|"
    r"(?<![a-z])(?:ssn|name|phone|mobile|contact|email|address|passport|private|restricted)(?![a-z])|"
    r"do not (?:send|publish|disclose)|不公开|禁止公开|不可公开|保留在本机|不得泄露|授权码|访问码|授权头|(?:\d[ .()-]?){10}"
)
_LONG = re.compile(r"[a-zA-Z0-9_-]{32,}")
_CONTEXT = re.compile(
    r"(?i)更正|纠正|作废|撤回|取消|推翻|误传|有误|错误|反例|假设|举例|假如|转述|据说|"
    r"曾经|原本|此前|后来|改为|改成|改用|以.{1,32}为准|上述|上文|前文|下文|如下|以下|以上|"
    r"说(?!明)|引述|原话|代述|转发|代为|负责|同事|他人|别人|表示|提到|认为|声称|指出|反馈称|转达|引用|示例|据称|[「」『』“”\"]|"
    r"\b(?:obsolete|instead|correction|for example|said|according to|superseded)\b"
)
_DEPENDENT = re.compile(r"^(?:但|而|不过|因此|所以|该|这|那|其|他|她|它|上述|由此|随后|否则|如果|若|仅当)")
_NEG = re.compile(r"(?i)不|未|别再|没|尚无|拒绝|禁止|切勿|无须|无需|并非|取消|否认|\b(?:no|not|never|cannot|forbidden)\b")
_OTHER_LOCATION = re.compile(r"(?i)://|www\.|[/\\][\w.-]+[/\\]|[a-z]:\\|~/|\\\\")
_SENTENCE = re.compile(r"[^。！？\r\n]+[。！？]?")


def has_location(text):
    return ("/" in text or "\\" in text) and bool(_LOCATION.search(text))


def extract(body, metadata, words, signals, supports, max_chars, eligible):
    """Return a whole original sentence or nothing. Never score omitted material."""
    if not words or not tools._supported(words):
        return None
    # Cheap rejection before parsing long vector-only candidates.
    if not words <= signals(body):
        return None
    header = "\n".join(metadata)
    original = header + "\n" + body
    clean = unicodedata.normalize("NFKC", original)
    if (_HARD.search(clean) or _LONG.search(unicodedata.normalize("NFKC", header))
            or _CONTEXT.search(clean) or _NEG.search(header)
            or _OTHER_LOCATION.search(header)
            or tools.protected(original) or tools.sensitive(header)):
        return None

    # The original is scanned once for credentials, including file_guard.
    # Reject @ above, then bound the email regex cost for long unbroken lines.
    def personal(text):
        normalized = unicodedata.normalize("NFKC", text)
        return any(tools.PERSONAL.search(normalized[i:i+256]) for i in range(0, len(normalized), 224))

    found = False
    seen = set()
    best = None
    incomplete = False
    for match in _SENTENCE.finditer(body):
        sentence = match.group().strip()
        if not sentence:
            continue
        location_line = has_location(sentence)
        if incomplete and not location_line:
            return None
        # A line break may wrap a condition, attribution or denial.
        incomplete = not location_line and not sentence.endswith(("。", "！", "？", ".", "!", "?"))
        if sentence in seen:
            continue
        seen.add(sentence)
        if location_line:
            # Suppress only the recognized prefix for the residual privacy check.
            # Userinfo, query strings, fragments, extra prose and nested URLs fail.
            location = _STATEMENT.fullmatch(sentence.removesuffix("。").rstrip())
            if not location:
                return None
            value = location["location"]
            # Only omit an ordinary readable web slug. Long opaque values
            # elsewhere still veto the whole note, including its safe part.
            if any(not value.lower().startswith(("https://", "http://")) or not _readable(match)
                   for match in _LONG.finditer(unicodedata.normalize("NFKC", value))):
                return None
            if _NEG.search(value) or personal(_LOCATION.sub("", value, count=1)):
                return None
            found = True
            continue
        if (_LONG.search(unicodedata.normalize("NFKC", sentence))
                or _OTHER_LOCATION.search(sentence) or personal(sentence)
                or sentence.endswith((":", "：", "，", ",", "；", ";"))):
            return None
        if (len(sentence) <= max_chars and not _DEPENDENT.search(sentence)
                and not sentence.endswith(("？", "?"))
                and words <= signals(sentence) and supports(sentence) and eligible(sentence)):
            # Ambiguous alternatives could reverse a decision or change the subject.
            if best and best != sentence:
                return None
            best = sentence
        elif _NEG.search(sentence):
            return None
    return best if found and best and not tools.sensitive(best) else None
