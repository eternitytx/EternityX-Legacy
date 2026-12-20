"""Literal project names and source identity in one authorized snapshot.

These helpers never read the store. In particular a repository prefix, a
similar spelling, and an inferred project are not aliases.
"""
from hashlib import sha256
import json
import re
import unicodedata

import curator_discovery as local
import evolution
import project_evidence
from ranking import normalize


# Reject technical paths, files and options as a whole, before looking for
# names. A separator or suffix is meaningful: a-b-c != a_b_c != a-b.
_TECH = re.compile(
    r"(?<![A-Za-z0-9])(?:--?[A-Za-z0-9]|[A-Za-z0-9_.-]*[/\\@]|[A-Za-z0-9_-]+\.[a-zA-Z0-9])"
    r"[a-zA-Z0-9_.:/\\@=+-]*")
_CODE = r"[A-Za-z][A-Za-z0-9]{0,19}(?:[-_][A-Za-z0-9]{1,20})+|[A-Z][a-z0-9]+(?:[A-Z][A-Za-z0-9]+)+"
_TOKEN = re.compile(r"(?<![a-zA-Z0-9_./\\@+-])(" + _CODE + r")(?![a-zA-Z0-9_/\\@+-]|\.[A-Za-z0-9])")
# Only title case in a subject position. Ordinary words inside prose do not
# become a multi-word project because an analysis suggested them.
_COMPOUND = re.compile(r"([A-Z][A-Za-z0-9_-]+(?:[ \t]+[A-Z][A-Za-z0-9_-]+){1,3})"
                       r"(?=$|[\s:：，,。;；（(【】|·]|[一-鿿])")
_COMMON = re.compile(
    r"^(?:本次|仅限|本机|目前|新建|调整|关于|进行|修复|系统|更新|基于|通过|已|将|从|为|在|"
    r"需要|计划|要求|后续|优化|继续|使用|默认|保持|完成|支持|操作|管理|自动化|日常|统一|所有)"
    r"|(?:的|用户|人员|成员|账号|团队|命令|操作|开关|模式|功能|规则|规范|要求|设置|说明|限制|版本|偏好|记录|报告)$")
_TECH_WORDS = evolution._GENERIC | set("""
action actions archive assets auth auto backend bridge ci cli cmd config configs css db dist docker
end engine env example examples extension files flow front frontend gateway git gui html io js json
lib library lock log logs md mock node modules npm ops package packages path plugin post pre processing
qa read repo repository requirements runtime sample scripts shell sql src static storage temp tmp
tool tools type ui utils worker yaml yml
""".split())
_GENERIC_FLOW = re.compile(r"^(?:公共|基础|通用|内部|自动|日常|每周|每日|每月|工单|资料|数据|工作|业务|项目|系统|子|主|"
                           r"审核|复核|质检|客服|排班|导入|采集|培训|归档|回归|测试|导出|阶段|处理|流程|模块|组件|任务|服务)+$")
_ALIAS = (r"(?:又称|别名|简称|也叫|曾用名|项目代号|内部代号|代号|仓库名(?:称)?|英文名(?:称)?|中文名(?:称)?)"
          r"(?:是|为|叫做)?|(?i:(?<![a-z])(?:also known as|a\.?k\.?a\.?|alias|formerly known as|"
          r"code ?name|english name|chinese name)(?: is)?(?![a-z]))")
_SUBFLOW = r"(?:子工作流|子流程|子模块|子系统|工作流名称|模块名称|专项流程|(?i:\bsub(?:-| )?(?:workflow|module)\b))(?:名(?:称)?)?(?:是|为|叫做)?"
_VALUE = r"[一-鿿A-Za-z0-9][一-鿿A-Za-z0-9_-]{1,39}|[A-Za-z0-9_-]+(?:[ \t]+[A-Za-z0-9_-]+){1,3}"
_DECLARATION = re.compile(
    rf"(?:(?P<alias>{_ALIAS})|(?P<subflow>{_SUBFLOW}))"
    rf"[ \t:：=「《“\"'（(]*(?P<label>{_VALUE})(?=$|[\n,，。;；、」》”\"'）)!！]|[.](?:\s|$))")
_PAREN = re.compile(r"(?<=[一-鿿])[（(]([A-Za-z][A-Za-z0-9 _-]{1,39})[）)]"
                    r"|(?<=[a-zA-Z0-9])[（(]([一-鿿]{2,16}(?:平台|工作台|系统|项目|工作流|看板|工具包))[）)]")
_NEGATED = re.compile(r"不(?:再|是|用|叫|作)|无关|取消|曾误|作废|无效|拟用|暂名|"
                      r"(?i:\b(?:not|never|unrelated|incorrect|unconfirmed|proposed|possible)\b)")


def key(label):
    if (not isinstance(label, str) or not 2 <= len(label) <= 40
            or _COMMON.search(label) or _GENERIC_FLOW.fullmatch(label)):
        return ""
    value = local._key(label)
    if not value or re.search(r"[./\\@]|[_-]{2}|^[_-]|[_-]$|\d{5}", value):
        return ""
    if value.isascii():
        words = re.split(r"[ _-]+", value)
        if (all(w in _TECH_WORDS or re.fullmatch(r"v?\d+", w) for w in words)
                or re.fullmatch(r"(?:(?:test|build|version|release|v)[_-]?)?\d+", value)
                or re.search(r"(?:^| )(?i:and|or|for|to|the|with|has|is|are)(?: |$)", value)):
            return ""
    return value


def visible(text):
    """Preserve punctuation as boundaries; never stitch fragments together."""
    return _TECH.sub(" ", unicodedata.normalize("NFKC", text))


def tokens(line, lead):
    compound = _COMPOUND.match(lead)
    if compound and key(compound[1]):
        yield compound[1]
    for token in _TOKEN.findall(line):
        if len(token) >= 4 and key(token):
            yield token


def declarations(text, subject="", *, implicit=False):
    """Return masked text and literal (kind, spelling) pairs from this source.

    During subject identification declarations are masked. Once the subject
    is known, also check that it is the actual head of the declaration.
    """
    found = []

    def capture(match):
        if match.re is _PAREN:
            label = match[1] or match[2]
            if label.isascii() and not (_TOKEN.fullmatch(label) or _COMPOUND.fullmatch(label)):
                return match[0]
            kind = "alias"
        else:
            label = match["label"]
            kind = "alias" if match["alias"] else "subflow"
        if not key(label) or re.search(r"已完成|已实现|目标|验收|上线|决定|必须|阶段|规则|方案|的", label):
            return match[0]
        start = max(text.rfind(sep, 0, match.start()) for sep in "。；;\n") + 1
        prefix = text[start:match.start()]
        if subject:
            # A named component in "X uses engine (Y)" does not rename X.
            # An explicit live assignment may have a stand-alone alias field.
            lead = normalize(prefix).strip(" ,:([【「《")
            if not (implicit and not lead and match.re is not _PAREN):
                relation = r"(?:下设|设有|包含|包括|下的|中的|的)?" if kind == "subflow" else r"(?:的)?"
                if not re.search(r"(?<![a-z0-9_-])" + re.escape(normalize(subject))
                                 + r"(?:项目)?\s*" + relation + r"$", lead):
                    return match[0]
        if (_NEGATED.search(prefix) or project_evidence._UNCERTAIN.search(prefix)
                or _NEGATED.search(text[match.end():match.end()+5])):
            return match[0]
        found.append((kind, label))
        return " " * len(match[0])

    plain = _DECLARATION.sub(capture, text)
    return _PAREN.sub(capture, plain), found


def source_keys(card):
    event = card["event"]
    # Do not treat a historical import batch as a single source. A cross-
    # client copy may keep the previous event ID as its source_event.
    return {("source", value) for value in (event.get("id"), event.get("source_event"),
            (card.get("astra") or {}).get("origin_id")) if value}


def source_groups(keys):
    """Collapse overlapping receipts transitively, including replay bridges."""
    parents, seen = {}, {}

    def root(uid):
        while uid != parents[uid]:
            parents[uid] = parents[parents[uid]]
            uid = parents[uid]
        return uid

    for uid, values in keys.items():
        parents[uid] = uid
        for value in values:
            other = seen.setdefault(value, uid)
            parents[root(other)] = root(uid)
    return {uid: root(uid) for uid in keys}


def identity(scope, name):
    # No sample ID, migration time, alias or member list can rename a project.
    payload = json.dumps([*scope, normalize(name)], ensure_ascii=False, separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()
