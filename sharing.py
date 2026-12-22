"""Deterministic local classification. Content eligibility never grants publishing rights."""

import re
import unicodedata

# A client is scoped to one space. A mention of another target is not a grant.
_AUDIENCE = re.compile(
    r"(?:小组|团队|项目|部门|工作室|组|空间|专班|事业部|[a-z0-9_-]{2,})\s*(?:内部|专用|专属|限定|可见)|"
    r"(?:仅供|仅发给|仅限|只发给|仅对|仅向|只对|只供|只允许)\s*[^。！？,，;；\n]{1,30}"
    r"(?:团队|项目|部门|小组|组|空间|成员|人可见|使用|查看|分享|访问)|"
    r"(?<![a-z])(?:for [\w -]{1,40} only|(?:team|project|group) [\w-]{1,32} only)(?![a-z])",
    re.I,
)
_UNCERTAIN_OWNER = re.compile(
    r"(?:归属|身份|作者|来源|负责人|贡献者)\s*[：:]?\s*(?:尚|暂|仍)?(?:不明(?:确)?|未知|不清楚?|存疑|待(?:确认|核实|核对|核)|未(?:确认|核实|核对))|"
    r"(?:待(?:确认|核实|核对)|尚未确认)\s*(?:归属|身份|作者|来源)|"
    r"\b(?:author|owner|attribution)\s*[:=]?\s*(?:unknown|unverified|unclear|pending)\b", re.I,
)
_SUGGESTION = re.compile(
    r"(?:ai|人工智能|助手|助理|模型|agent|chatgpt|codex|hermes)(?:生成|给出|提出)?的?\s*[：:]?\s*"
    r"(?:建议|推荐|提议|猜测|推测|推断|假设|未经确认|自动生成)|"
    r"(?:建议|提案|猜测)\s*(?:来自|来源[：:]?)\s*(?:ai|模型|助手)|"
    r"\b(?:ai|agent|assistant|model|codex|chatgpt|hermes)(?:'s)?[ -]+(?:generated|suggest\w*|recommend\w*|propos\w*)\b",
    re.I,
)
_IMPORTANT = re.compile(
    r"(?:本人|用户|我的?)(?:的)?(?:真实)?(?:身份|姓名|账号|角色|职务)(?:是|为|[：:])|"
    r"(?:本人|我)(?:就是|叫|是)(?:负责人|管理[员者]|[\u3400-\u9fff]{2,12}(?:的)?(?:负责人|管理员))|"
    r"(?:已决定|正式决定|重大决定|最终决定|决策已定|决定将|决定改为|决定启用|决定[：:])|"
    r"(?:授予|提升|开通|增加|允许|撤销|取消|永久|获得|开放).{0,20}(?:权限|管理员|读写权|管理权|访问权)|"
    r"权限(?:已)?(?:改为|调整|授予|分配|升级|开通|撤销)|"
    r"\b(?:my (?:name|identity|role) is|final decision|grant(?:ed)? (?:admin|write|read) (?:rights?|access))\b",
    re.I,
)


def pending_reason(title, body, kind, record=None):
    """Route unverified writer claims to a private draft before any publication.

    This is not a private-review verdict or permission to call a model.
    A decision needs evidence before activation, regardless of the wording.
    """
    text = unicodedata.normalize("NFKC", "。".join([title, body, *(record or {}).values()]))
    if _AUDIENCE.search(text):
        return "适用对象有限，请本人核对目标空间后再发布。"
    if _UNCERTAIN_OWNER.search(text):
        return "人员或来源归属待核实，先保留为私人草稿。"
    if _SUGGESTION.search(text):
        return "这是模型产生的建议或推断，需要本人确认。"
    if _IMPORTANT.search(text):
        return "涉及身份、权限或重要决定，需要本人确认。"
    if kind == "decision" and not record:
        return "先作为私人草稿核对来源和决定依据。"
    return None


# An explicit audience restriction applies to both automatic sharing and outgoing
# model material. It is not a permission check for the owner's local reads.
RESTRICTED = re.compile(
    "(?i:" + _AUDIENCE.pattern + ")|"
    r"(?:仅|只)\s*(?:(?:限|供|在|允许)\s*)?(?:本地|本机|本人|个人|自己|内部)|"
    r"(?:禁止|严禁|切勿|勿|请勿|别|不(?:允许|可|要|得|能|准)?)\s*(?:(?:自动|对外)\s*)?"
    r"(?:共享|分享|外发|外传|上传|同步|转发|公开|发布给|出端|上云|发送到云端|发给他人)|"
    r"保密|机密|私密|"
    r"(?i:(?<![a-z])(?:private|confidential|(?:do\s+not|never)\s+(?:share|forward|send|upload)|local[ -]only)(?![a-z]))|"
    r"(?:归属|身份|作者|来源)\s*(?:[:：]\s*)?尚?(?:不明(?:确)?|未知|存疑|待(?:核实|确认|核对|核)|未(?:确认|核实|核对))|"
    r"(?:待(?:确认|核实|核对)|尚未确认)\s*(?:归属|身份|作者|来源)"
)
# Conservative heuristics. The absence of a match is not a guarantee of anonymization.
RESERVED = re.compile(
    RESTRICTED.pattern + r"|待确认|未确认|待审核|未核实|"
    r"我|你|个人|隐私|私[人有密]|私聊|仅限|禁止|内部|机密|不[要能可得]?(?:公开|外传|分享|共享)|"
    r"账号|帐号|工号|电话|手机|联系方式|邮箱|地址|姓名|同事|微信|住址|客户|顾客|病历|身份证|"
    r"工资|薪水|薪酬|银行卡|账户|订单号|付款|凭据|口令|密钥|密码|授权码|证件|签名|"
    r"他[的是]|她[的是]|家里|家人|家庭|人名|具体人员|负责人|归属|待核实|不确定|可能|猜测|"
    r"\d{5}|\d+\.\d+\.|@|://|[/\\]|[\r\n]|"
    r"(?i:\b(?:my|our|me|private|secret|password|token|confidential|customer|address|phone|email)\b)"
)
REUSABLE = re.compile(
    r"团队经验|通用经验|团队规范|项目规范|操作规范|排查流程|验收流程|部署流程|排障流程|通用做法|"
    r"(?:备份|恢复|升级|发布|上线|部署|迁移|验收|构建|安装|合并|打包|回退|重启|提交|清理)(?:之?[前后时])"
)
STEPS = re.compile(
    r"先.{1,60}再|应当|必须|需要|校验|验证|核对|检查|测试|确认|确保|保留|避免|记录|回滚|还原"
)


def decide(c, title, body, kind, status):
    text = unicodedata.normalize("NFKC", title + "。" + body)
    hold = pending_reason(title, body, kind) if c["access"] == "write" and status == "active" else None
    if hold:
        code, reason, status = "restricted", hold, "draft"
    elif status != "active":
        code, reason = "inactive", "草稿和归档仅自己可见。"
    elif RESERVED.search(text):
        code, reason = "restricted", "含私人信息、受限内容或不确定表述，建议仅自己可见。"
    elif len(body) > 240 or kind != "experience":
        code, reason = "personal", "只有 240 字以内的可复用经验才会参与自动共享。"
    elif not (REUSABLE.search(text) and STEPS.search(body)):
        code, reason = "uncertain", "可复用的操作步骤不够明确，保留在个人空间。"
    else:
        code, reason = "reusable", "包含可以复用的操作步骤。共享前仍需核对人员和业务信息。"
    eligible = code == "reusable"
    allowed = eligible and c["access"] == "write" and bool(c.get("auto"))
    if eligible and not allowed:
        reason += "当前需本人确认后才能共享。"
    return {
        "rule": code,
        "reason": reason,
        "suggested": "shared" if eligible else "private",
        "scope": "shared" if allowed else "private",
        "status": status,
    }
