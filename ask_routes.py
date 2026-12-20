"""Read-only local retrieval routes for Ask. No question or result cache."""

from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo
from hashlib import blake2b
from secrets import token_bytes
from heapq import nlargest
import json
import math
import re
import unicodedata

import numpy as np

import agent_tools as tools
import ranking


class LocalTerms:
    """Bounded, per-Store term fingerprints. No query, raw candidates, IDs or verdicts."""

    def __init__(self):
        self.seed = token_bytes(32)
        self.entries = OrderedDict()
        self.room = 600_000

    def _digest(self, value):
        return blake2b(value.encode(), key=self.seed, digest_size=16).digest()

    def intersection(self, words, tokenize):
        # This lookup lives for one request inside search_gate. Only the digests
        # for tokenized source material survive, and ACLs are checked on every pass.
        wanted = {self._digest(t): t for t in words}

        def find(text):
            if not text or not wanted:
                return set()
            key = (tokenize, self._digest(text))
            found = self.entries.get(key)
            if found is None:
                found = frozenset(self._digest(t) for t in tokenize(text))
                self.room -= max(48,len(found))
                self.entries[key] = found
                while self.room < 0:
                    _, removed = self.entries.popitem(last=False)
                    self.room += max(48,len(removed))
            else:
                self.entries.move_to_end(key)
            return {t for h,t in wanted.items() if h in found}

        return find


def probes(store, words, tokenize):
    if not hasattr(store, "ask_terms"):
        store.ask_terms = LocalTerms()
    return store.ask_terms.intersection(words, tokenize)

try:
    import evolution
except ModuleNotFoundError as error:
    if error.name != "evolution":
        raise
    evolution = None

try:
    import adaptation
except ModuleNotFoundError as error:
    if error.name != "adaptation":
        raise
    adaptation = None


# Remove conversational scaffolding, not negation or the objects of the question.
_CHAT = re.compile(
    r"还记得|帮忙|帮我|查一下|找一下|想知道|能不能|可不可以|请告诉|跟我说|"
    r"上回|上次|那次|当时|后来|原来|来着|之前|以前|曾经|记得|说过|提过|"
    r"应该|需要|一般|时候|为什么|怎么办|哪儿|谁来|有没有|有过|一下|究竟|"
    r"多久|几个|几次|多少|哪种|哪一|哪些|怎么|怎样|什么|如何|是否|啥|"
    r"\b(?:could|would|should|have|does|please|about|tell|again|remember|me|my|our)\b"
)
_QUESTION = re.compile(r"[?？]|怎么|哪|多少|什么|怎样|多久|谁|为什么|是否|能否|请问|来着|查一下|帮我|找一下|还记得|\b(?:what|where|why|how|when)\b")
_IDENTIFIER = re.compile(r"(?<![a-z0-9_])(?:[a-z]+\d+[a-z0-9_]*|\d+(?:\.\d+)*)(?![a-z0-9_])")


_ZONE = ZoneInfo("Asia/Shanghai")
_RELATIVE = re.compile(
    r"(?P<day>大前天|前天|昨天|昨日|昨晚|今天|今日(?!头条)|今晚|\byesterday\b|\btoday\b)"
    r"|(?P<week>上上|上|本|这)(?:个)?(?:周|星期|礼拜)(?P<weekday>[一二三四五六日天])?"
    r"|\b(?P<english>last|this) week\b"
)


@dataclass(frozen=True)
class RevisionWindow:
    """Local calendar interval on current visible revisions, never a historical ACL bypass."""

    start: date
    stop: date

    def scope(self, allowed):
        where, args = allowed
        bounds = tuple(datetime.combine(day, time.min, _ZONE).isoformat() for day in (self.start, self.stop))
        return (where + " AND julianday(n.updated)>=julianday(?) AND julianday(n.updated)<julianday(?)",
                (*args, *bounds))

    def label(self):
        if self.start >= self.stop:
            return "涉及多个时间范围，请分别查询"
        first = self.start.isoformat()
        end = self.stop - timedelta(days=1)
        days = first if end == self.start else first + " 至 " + end.isoformat()
        return "按版本更新时间筛选 · 上海时间 " + days


def requested_window(query):
    dates_found = list(_RELATIVE.finditer(ranking.normalize(query)))
    if not dates_found:
        return None
    today = datetime.now(_ZONE).date()
    windows = set()
    for match in dates_found:
        if day := match["day"]:
            back = {"大前天": 3, "前天": 2, "昨天": 1, "昨日": 1, "昨晚": 1, "yesterday": 1}.get(day, 0)
            first, length = today - timedelta(days=back), 1
        else:
            back = {"上上": 2, "上": 1, "last": 1}.get(match["week"] or match["english"], 0)
            first = today - timedelta(days=today.weekday(), weeks=back)
            length = 7
            if weekday := match["weekday"]:
                first += timedelta(days="一二三四五六日".index(weekday.replace("天", "日")))
                length = 1
        windows.add(RevisionWindow(first, first + timedelta(days=length)))
    # Do not silently choose one date or widen an ambiguous request.
    return windows.pop() if len(windows) == 1 else RevisionWindow(today, today)


def reformulate(focus):
    parts = _CHAT.sub(" ", _RELATIVE.sub(" ", focus))
    return " ".join(re.findall(r"[a-z0-9_#-]+|[\u3400-\u9fff]+", parts))


# The general agent signal tokenizer intentionally ignores single letters.
# In Ask, a one-letter prefix or a leading # can still be a significant ID.
_CODE = re.compile(r"(?<![a-z0-9_])(?:[a-z][a-z0-9]{0,20}[-#_]|#)\d+(?![a-z0-9_])")
_FULL_DAY = re.compile(r"(\d{4})(?:年|[-/])(\d{1,2})(?:月|[-/])(\d{1,2})[日号]?")
_MONTH_DAY = re.compile(r"(\d{1,2})月(\d{1,2})[日号]")


def signals(text):
    terms = tools._signals(text)
    if any(ch in text for ch in "-#_－＃＿"):
        terms.update(_CODE.findall(ranking.normalize(text)))
    return terms


# Merge only simple, self-contained statements. A subject in the title and
# body is mandatory so two teams sharing generic instructions stay distinct.
_PRACTICE = re.compile(
    r"(?P<subject>[a-zA-Z0-9_.#\-\u3400-\u9fff]{2,36}?)"
    r"(?:(?:制作|编写|撰写|填写|生成)时)?"
    r"(?P<mode>统一|一律|默认|固定|通常|一般|优先|必须)?"
    r"(?P<verb>采用|使用|选用|用|设置为|设为)(?P<value>[^。！?？!，,;；\n]{1,96})[。.]?"
)
_HEADING_SUFFIX = re.compile(r"的?(?:格式|排版|工具|偏好|配置|设置|规则|要求|规范|说明|指引|方式){0,3}")


def citation_key(title, excerpt):
    title = tools.comparable(title)
    excerpt = tools.comparable(excerpt)
    ordinary = (title, excerpt)
    if len(excerpt) > 160 or "…" in excerpt:
        return ordinary
    match = _PRACTICE.fullmatch(excerpt)
    if not match:
        return ordinary
    subject = match["subject"]
    if not title.startswith(subject) or not _HEADING_SUFFIX.fullmatch(title[len(subject):]):
        return ordinary
    mode = {"一律": "统一", "一般": "通常"}.get(match["mode"], match["mode"])
    verb = "设为" if match["verb"].endswith("为") else "采用"
    return subject, mode, verb, match["value"]


def different_codes(text, wanted):
    """Do not attribute a receipt for Q-13 to Q-12 just because Q-12 is in the heading."""
    if not wanted:
        return False
    found = set(_CODE.findall(ranking.normalize(text)))
    for code in wanted - found:
        prefix = code.rstrip("0123456789")
        if any(other.startswith(prefix) for other in found):
            return True
    return False


def dates(text, *, evidence=False):
    """Canonicalize complete, valid calendar dates. Keep times and versions exact."""
    result = set()
    for value in tools._DATE.findall(ranking.normalize(text)):
        day = _FULL_DAY.fullmatch(value)
        if day:
            try:
                parsed = date(*map(int, day.groups()))
                value = parsed.isoformat()
                if evidence:
                    result.add(parsed.strftime("%m月%d日"))
            except ValueError:
                pass
        elif short := _MONTH_DAY.fullmatch(value):
            value = "%02d月%02d日" % tuple(map(int, short.groups()))
        result.add(value)
    return result


def different_days(text, wanted):
    full = {day for day in wanted if _FULL_DAY.fullmatch(day)}
    issued = {day for day in dates(text) if _FULL_DAY.fullmatch(day)}
    return bool(full and issued and not full <= issued)


def named_terms(question, words):
    # A named product in a mixed-language request is not interchangeable
    # with an unrelated product that has the same Chinese description.
    if not re.search(r"[\u3400-\u9fff]", question):
        return set()
    question = unicodedata.normalize("NFKC", question)
    return {name.casefold() for name in re.findall(r"[a-zA-Z][a-zA-Z0-9_]+", question)
            if name != name.lower() and name.casefold() in words}


def identifiers(text):
    # Dates have their own exact comparison. Keep the digits of issue/build IDs.
    return set(_IDENTIFIER.findall(tools._DATE.sub(" ", ranking.normalize(text))))


_COST = re.compile(r"多少钱|价格|价钱|售价|单价|票价|费用|造价|报价|花了多少|预算|[\u3400-\u9fff]费(?:是|为)?多少|\b(?:price|cost)\b")
_COUNT = r"(?:\d[\d,.]{0,22}|[零〇一二三四五六七八九十两百千万亿半]{1,16})"
_MONEY = re.compile(r"[¥$€£]|" + _COUNT + r"\s*(?:[美欧日港]?[元块]|人民币)|免费|免收|\b(?:usd|cny)\b", re.I)
_COST_EVIDENCE = re.compile(r"价格|售价|费用|免费|收费|预算|报价|票价|\b(?:price|cost)\b")
_TIME = re.compile(r"何时|什么时候|几月|几号|几点|哪天|哪一天|哪一年|\bwhen\b")
_TIME_EVIDENCE = re.compile(
    r"(?:周|星期|礼拜)[一二三四五六日天]|[昨今明后]天|[上下本][午周月]|早上|早晨|晚上|"
    + _COUNT + r"(?:年|月|日|时|分|点|号|[:：]\d)|\b(?:am|pm)\b"
)
_PLACE = re.compile(r"在哪(?:儿|里|个地方)|地点|什么地方|放哪儿|\bwhere\b")
_PLACE_EVIDENCE = re.compile(
    r"位于|在(?![周日]|星期|今天|明天|昨天)|(?:门|楼|层|柜|室|厅|站|馆|区|侧|角|处|店|路|间|箱|库|架|台|旁|附近|对面|里面)|"
    r"\b(?:at|in|inside|near)\b"
)
_COLOR = re.compile(r"什么颜色|哪种颜色|何种颜色")
_COLOR_EVIDENCE = re.compile(r"色|[红橙黄绿青蓝紫黑白灰粉棕褐金银]")
_UNIT = re.compile(r"(?:多少|几)\s*(厘米|毫米|公里|千米|平方米|千瓦|毫升|分钟|小时|公斤|千克|[瓦米升克吨秒天人次台张个])")
_ROLE = re.compile(r"([\u3400-\u9fff]{2}人|[\u3400-\u9fff][长方])(?:是|为)?谁|的([\u3400-\u9fff]{2}人)[?？]?$")
_DETAIL = re.compile(r"(?:哪种|哪款|哪个|什么样的|是否|能否)([\u3400-\u9fff]{4,})")
_OBJECT = re.compile(r"的([\u3400-\u9fff]{3,10}?)(?:在哪|多少钱|是什么)")
_WHO = re.compile(r"谁(?:来|在|曾经|会)?([\u3400-\u9fff]{2})")

# A date is not a time of day, and the name of an attribute is not a value.
_CLOCK_QUERY = re.compile(
    r"几点(?!建议|提示|理由)|时刻(?:是|为|[?？]|$)|(?:发车|起飞|出发|到站)(?:时刻|时间)|\bwhat time\b"
)
_CLOCK_VALUE = re.compile(
    r"(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?!\d)|正午|午夜|"
    r"(?<!\d)(?:[01]?\d|2[0-3]|[零〇一二三四五六七八九十两]{1,3})\s*(?:点(?!赞)|时(?!间|长)|[ap]m\b)"
)
_DEGREE_QUERY = re.compile(
    r"几度|多少(?:摄氏|华氏)?度|(?:水温|温度|室温|气温|体温)(?:是|为|应|需|在|[?？]|$|多少)"
    r"|\b(?:what|which) temperature\b"
)
_DEGREE_VALUE = re.compile(r"(?:摄氏|华氏)\s*" + _COUNT + "|" + _COUNT + r"\s*(?:(?:摄氏|华氏)?度|°\s*[cf]?)")
_ID_NOUN = r"(?:编号|序号|编码|单号|批次号|型号|款号|货号|车次|航班号|识别码|标识码|序列号)"
_ID_QUERY = re.compile(_ID_NOUN + r"\s*(?:是|为|叫)?\s*(?:多少|什么|哪|几|[?？]|$)"
                       r"|(?:什么|哪个|哪一)" + _ID_NOUN + r"|\b(?:serial|reference) number\b")
_ID_VALUE = re.compile(
    r"(?<![a-z0-9_])(?:[a-z]{1,20}[-_#]?\d+[a-z0-9_-]*|#\d+)(?![a-z0-9_])"
    r"|(?:" + _ID_NOUN + r"\s*(?:是|为|[:#])?\s*|^)\d{1,18}(?![a-z0-9年月日时点元个份人:./-])"
    r"|(?:序号|编号|型号)(?:是|为|:)?\s*[a-z]{2,20}\b"
)
# A standalone noun may be a heading. A question or a separate attribute
# after the topic is more specific and needs a corresponding value.
_MATERIAL_QUERY = re.compile(
    r"什么材料|哪种材料|(?:用料|材质|材料|面料)(?:是|为|[?？])|\s\S*(?:用料|材质|材料|面料)$"
)
_MATERIAL_VALUE = re.compile(
    r"(?:材质|面料|用料|材料)(?:是|为|采用|[:：])\s*(?!未知|尚未|待定|暂未|未定|未填|没有|不明)[\w\u3400-\u9fff]+|"
    r"制成|木材|金属|不锈钢|塑料|玻璃|陶瓷|橡胶|硅胶|聚酯|涤纶|尼龙|亚克力|棉|亚麻|丝绸|羊毛|绒|"
    r"(?:使用|采用|选用)[\u3400-\u9fff]{1,10}(?:板|石|胶|合金|织物)|"
    r"铜|铝|铁|钢|竹|木|纸|皮革|纱|(?<!发|宣|公|分|遍)布"
)
_QUANTITY_QUERY = re.compile(
    r"(?:数量|数目|总数|席位数|人数|名额|件数|份数|页数|容量)(?:是|为|有|[?？]|$)|多少(?!钱|元|度|摄氏|华氏)|"
    r"几(?:个|本|座|位|份|名|人|台|件|张|套|辆|席|把|箱|页|组|枚|支)|\bhow (?:many|much)\b"
)
_QUANTITY_VALUE = re.compile(
    r"(?<![a-z0-9_.:#-])\d+(?:\.\d+)?(?![a-z0-9.:/-]|年|月|日|点|元)"
    r"|[零〇一二三四五六七八九十两百千万亿半]{1,16}\s*(?:个|本|座|位|份|名|人|台|件|张|套|辆|席|把|箱|页|组|枚|支|小时|分钟|秒|天|米|克|升|瓦|吨|次)"
    r"|(?:数量|总数|数目|名额)(?:为|是|:)\s*" + _COUNT + r"|不限量|不限人数|无上限"
)


_NEGATION = re.compile(
    r"禁止|不得|不能|不应|不要|不允许|不再|无须|无需|尚未|还没|未能|未通过|未上线|未发布|"
    r"从未|(?<!有)没有|不支持|不可|未获|不予|切勿|\b(?:never|cannot|not|forbidden)\b"
)


def negative_request(query):
    # A neutral yes/no question can legitimately have a positive answer.
    return bool(_NEGATION.search(query) and not re.search("是否|有没有|是不是|能不能", query))


def negative_evidence(query):
    """Bind a negated action to its own clause, not an unrelated prohibition."""
    if not negative_request(query):
        return None
    action = re.search(r"(?:禁止|不得|不能|不应|不要|不允许|不再|无须|无需|不可|切勿)([\u3400-\u9fff]{1,8})", query)
    if not action:
        return _NEGATION
    verb = re.split("什么|哪些|哪种|谁|啥|几", action[1], maxsplit=1)[0][:2]
    if not verb:
        return _NEGATION
    phrase = r"(?:采用|使用|用)" if verb in {"采用", "使用", "用"} else re.escape(verb)
    return re.compile(r"(?:" + _NEGATION.pattern + r")[^，。；！？,;.!?\n]{0,10}" + phrase)


def constraints(query):
    """Require a trace of an explicitly requested attribute, not just its subject."""
    negative = negative_evidence(query)
    cost = bool(_COST.search(query))
    time = bool(_TIME.search(query))
    place = bool(_PLACE.search(query))
    color = bool(_COLOR.search(query))
    clock = bool(_CLOCK_QUERY.search(query))
    degrees = bool(_DEGREE_QUERY.search(query))
    identifier = bool(_ID_QUERY.search(query))
    material = bool(_MATERIAL_QUERY.search(query)) and not re.search(r"提交|申请|办理|报名|送审|申报", query)
    units = [re.compile(_COUNT + r"\s*" + unit) for unit in _UNIT.findall(query)]
    quantity = not (cost or clock or degrees or identifier or time or units) and bool(_QUANTITY_QUERY.search(query))
    roles = [(role or tail).removesuffix("人") for role, tail in _ROLE.findall(query)]
    details = [tools._signals(value) for value in _DETAIL.findall(query) + _OBJECT.findall(query)]
    cost_words = tools._signals(query) if cost else set()
    actions = [value for value in _WHO.findall(query) if value[0] not in "的了呢啊有是能可把"]

    def priced(text):
        # An amount for another object elsewhere in a note cannot establish
        # the requested price. A bare amount can be scoped by its heading.
        for clause in re.split(r"[。；!?！？;\n]", text):
            if _COST_EVIDENCE.search(clause):
                return True
            amount = _MONEY.search(clause)
            if amount and (amount.start() <= 2 or cost_words & tools._signals(clause)):
                return True
        return False

    def supported(text):
        if negative and not negative.search(ranking.normalize(text)):
            return False
        if cost and not priced(text):
            return False
        if clock or identifier or degrees or quantity:
            normalized = ranking.normalize(text)
            if clock and not _CLOCK_VALUE.search(normalized):
                return False
            if identifier and not _ID_VALUE.search(normalized):
                return False
            if degrees and not _DEGREE_VALUE.search(normalized):
                return False
            if quantity and not _QUANTITY_VALUE.search(normalized):
                return False
        if time and not clock and not (tools._DATE.search(text) or _TIME_EVIDENCE.search(text)):
            return False
        if material and not _MATERIAL_VALUE.search(text):
            return False
        if place and not _PLACE_EVIDENCE.search(text):
            return False
        if color and not _COLOR_EVIDENCE.search(text):
            return False
        if any(not unit.search(text) for unit in units) or any(role not in text for role in roles):
            return False
        if any(value[0] not in text and value[-1] not in text for value in actions):
            return False
        return all(not detail or detail & tools._signals(text) for detail in details)

    if not (negative or cost or time or place or color or roles or units or details or actions
            or clock or identifier or degrees or quantity or material):
        return None
    return supported


def _scope(db, c, p):
    if p.topic:
        return tools.candidates(db, (c["project"], c["user"]), dict(topic=p.topic, branch=p.branch))
    return ("""n.project=? AND n.status='active' AND (
               (n.owner=? AND ?=1 AND n.scope='private') OR
               (n.scope='shared' AND NOT EXISTS (SELECT 1 FROM project_records p
                  WHERE p.note=n.id AND p.revision=n.revision)))""",
            (c["project"], c["user"], c["private"]))


def permissions(db, c, p, policy):
    """All routes use the same visible revision set, including vector cache keys."""
    where, args = _scope(db, c, p)
    excluded = [uid for uid in policy.weights if not policy.weight(uid)]
    if excluded:
        where += " AND n.id NOT IN (SELECT value FROM json_each(?))"
        args += (json.dumps(excluded),)
    return where, args


@dataclass(frozen=True)
class Policy:
    weights: dict
    semantic: float
    reader: tuple | None = None

    def weight(self, uid):
        return max(0., min(2., float(self.weights.get(uid, 1.))))


def policy(db, c):
    # Missing extensions are neutral. An installed filter failure must not
    # silently retry with unrestricted visibility.
    reader = ranking.require_reader(db, c)
    weights = evolution.hints(db, c) if evolution else {}
    tune = adaptation.tune(db, c) if adaptation else {}
    return Policy(weights, max(0., min(2., float(tune.get("semantic_weight", 1.)))), reader)


@dataclass(frozen=True)
class Passage:
    similarity: float
    title: float
    chunk: int

    @property
    def score(self):
        return max(self.similarity, self.title - .08)


def semantic(db, store, allowed, vectors, policy, cap):
    """Score authorized current vectors in one pass, including zero-overlap notes."""
    if not vectors or not policy.semantic:
        return {}
    probes = np.stack(vectors)

    def stream():
        for spans, matrix in store.vectors.batches(db, allowed, store.encoder.key, probes.shape[1], reader=policy.reader):
            scores = np.einsum("ij,kj->ik", matrix, probes, optimize=False)
            # A reformulation can strengthen but never replace the original query.
            if len(vectors) > 1:
                scores[:, 0] += .35 * np.maximum(0., scores[:, 1] - scores[:, 0])
            offset = 0
            for uid, size in spans:
                start, offset = offset, offset + size
                if size < 2 or not policy.weight(uid):
                    continue
                body = scores[start + 1:offset, 0]
                chunk = int(body.argmax()) if size > 2 else 0
                passage = Passage(float(body[chunk]), float(scores[start, 0]), chunk)
                if math.isfinite(passage.score) and passage.score >= .45:
                    yield uid, passage

    return dict(nlargest(cap, stream(), key=lambda pair: (pair[1].score, pair[0])))


@dataclass(frozen=True)
class Mixed:
    position: int
    score: float
    similarity: float
    chunk: int

    @property
    def bonus(self):
        # Preserve rank()'s alternating heading/passage order. A heading may
        # rank very well even when its body has a smaller dot product.
        return .42 * 5 / (5 + self.position) + .14 * max(0., self.score)


def mixed(db, store, allowed, query, vectors, policy, limit):
    """Run the native hybrid route before lexical truncation, not on its winners."""
    if not vectors or not policy.semantic:
        return {}
    # The public search feature cache must not retain text from unscreened
    # candidates. Only IDs, scores and chunk numbers cross this route.
    overlap = probes(store, ranking.terms(query), ranking.terms)

    def lexical(title, body):
        # The ranker uses set intersections with this query only. Exact substring
        # tests still see the current normalized fields, including punctuation.
        heading = overlap(title)
        return ranking.normalize(title), ranking.normalize(body), heading, heading | overlap(body)

    results = ranking.rank(db, allowed, query, vectors[0], limit, store.encoder.key,
                           lexical, store.vectors, reader=policy.reader)
    return {uid: Mixed(i, score, sim, chunk)
            for i, (score, uid, sim, _, chunk) in enumerate(results)}


def rows(db, allowed, words, extra=(), *, only_ids=False, topic=False):
    """FTS, separate semantic IDs, and dossier metadata share one ACL predicate."""
    where, args = allowed
    if only_ids:
        if not extra:
            return
        where += " AND n.id IN (SELECT value FROM json_each(?))"
        args += (json.dumps(list(extra)),)
    elif not topic and words and db.execute("SELECT 1 FROM keywords LIMIT 1").fetchone():
        tokens = sorted(ranking.terms(" ".join(words)))[:64]
        if tokens:
            # A single ID list keeps selective FTS probes on the notes ID index.
            # Metadata isn't indexed by FTS, so include current dossier rows.
            where += """ AND n.id IN (
                SELECT id FROM keywords WHERE keywords MATCH ?
                UNION ALL SELECT value FROM json_each(?)
                UNION ALL SELECT d.note FROM project_records d JOIN notes m
                ON m.id=d.note AND m.revision=d.revision
                WHERE m.project=? AND m.owner=? AND ?=1 AND m.scope='private' AND m.status='active')"""
            # The dossier arm reuses only the project, user, private triple.
            # The optional exclusion list is bound once in the outer predicate.
            args += (" OR ".join(f'"{token}"' for token in tokens), json.dumps(list(extra)), *args[:3])
    sql = """SELECT n.id,n.revision,n.title,n.body,n.client,n.kind,n.scope,n.updated,
                    n.related,n.owner,p.payload
             FROM notes n LEFT JOIN project_records p ON p.note=n.id AND p.revision=n.revision
             WHERE """ + where
    for row in db.execute(sql, args):
        yield row, json.loads(row["payload"]) if row["payload"] else {}


def weak_match(words, common, title, passage, natural, semantic_only, mixed=None, *, named=False):
    """Admit a lead for inspection, never use a weak hit as stage evidence."""
    if len(words) < 2:
        return False
    # Keyword queries need corroboration from both retrieval routes. A
    # distinct title and body anchor can support a weaker similarity; a
    # single product name needs a leading result with a close passage.
    if not natural:
        if not (mixed and passage and mixed.position < 3 and len(common) * 5 >= len(words)):
            return False
        if len(common) >= 2 and title and common - title:
            return mixed.similarity >= .60
        return (len(common) >= 2 or (named and mixed.position == 0)) and (
            mixed.similarity >= .63 and (bool(common - title) or mixed.similarity >= passage.title - .08)
        )
    # A heading alone can identify an object without answering the question.
    if mixed and mixed.position < 6 and common and mixed.similarity >= .48:
        return True
    if not common:
        similarity = passage.similarity if passage else mixed.similarity if mixed else 0.
        return semantic_only and similarity >= .61
    if passage and passage.score >= .53:
        return True
    # Overlapping bigrams of one short noun count as just one clue. A low
    # semantic score should not veto an independently strong lexical match.
    independent = len({letter for term in common for letter in term if not letter.isascii()}) >= 4
    ranked = mixed and mixed.position < 3 and mixed.similarity >= .40
    return (independent and len(common) >= 2 and (ranked or len(common) * 5 >= len(words))) or (
        len(common & title) >= 2 and len(common) * 2 >= len(words)
    )


def linked_ids(db, c, seeds):
    # Explicit links only from one's own private sources. Limit expansion before
    # fetching any payload, then re-check ACL, scope and sensitivity in rows().
    ids = []
    for hit in seeds:
        ids.extend(hit.links[:16])
    if evolution and seeds and c["private"]:
        ids.extend(evolution.neighbors(db, c, [s.source["id"] for s in seeds])[:32])
    return tuple(dict.fromkeys(ids))[:48]


def direction(parent, child):
    """An extension's list of neighbors does not establish direction or meaning."""
    a, b = parent.source, child.source
    if (parent.omitted or child.omitted or a["scope"] != "private" or b["scope"] != "private"
            or tools.group(a) != tools.group(b) or a["id"] == b["id"]):
        return ""
    forward = b["id"] in parent.links
    reverse = a["id"] in child.links
    if forward and reverse:
        return "↔"
    return "→" if forward else "←" if reverse else ""


def citation_paths(selected):
    """A two-hop forest over the displayed citations only, including direct hits.

    Preserve the real arrow even on a reverse lookup. Keep a prefix only if
    it has no reported continuation, and visit a citation at most once.
    """
    seen, tips = set(), {}
    for i, start in enumerate(selected[:3], 1):
        if start.weak or start.source["scope"] != "private" or i in seen:
            continue
        frontier = {i: f"[{i}]"}
        seen.add(i)
        for _ in range(2):
            following = {}
            for j, hit in enumerate(selected, 1):
                if j in seen:
                    continue
                for k, path in frontier.items():
                    arrow = direction(selected[k - 1], hit)
                    if arrow:
                        following[j] = path + arrow + f"[{j}]"
                        tips.pop(k, None)
                        seen.add(j)
                        break
            if not following:
                break
            tips.update(following)
            frontier = following
    return list(tips.values())


# Only a narrowly named inventory question may change the search focus. Do
# not drop extra conditions (dates, negative wording, environment, etc.).
_SERVICES = re.compile(
    r"(?:请问|查一下|帮我查一下|列出)?"
    r"(?P<host>[\u3400-\u9fffa-z0-9_ -]{1,48}?(?:服务器|主机))"
    r"(?:上(?:面)?)?(?:现在|当前|目前)?"
    r"(?:(?:部署|运行|承载)(?:了|着)?|有)(?:哪些|什么)(?:应用)?服务[?。]?"
)
_UNCERTAIN_DEPLOYMENT = re.compile(
    r"不|未|否|无|没有|没能|尚|计划|拟|将|预计|准备|打算|可能|假设|如果|若|待|建议|"
    r"曾|之前|原先|过往|历史|旧版|取消|暂停|下线|停用|停止|停机|撤销|撤回|迁出|迁移|移除|"
    r"失败|测试中|演示|示例|[?？]|\b(?:not|never|plan|pending|stopped|retired)\b"
)
_INVENTORY = re.compile(r"(?:部署|服务|应用|运行)(?:清单|索引|目录|台账|列表)")


def deployment_host(query):
    match = _SERVICES.fullmatch(query)
    if match and not _UNCERTAIN_DEPLOYMENT.search(match["host"]):
        return match["host"].strip()
    return ""


def deployment_record(host, title, body, meta):
    """Return a literal deployment sentence or an index to inspect, never a guessed service."""
    evidence = meta.get("evidence", "")
    material = ranking.normalize("\n".join((title, body, evidence)))
    if (meta.get("stage") in ("proposed", "decided", "tested")
            or _UNCERTAIN_DEPLOYMENT.search(material)):
        return None
    name = ranking.normalize(title)
    if name in (host, "服务", "应用"):
        return None
    if _INVENTORY.fullmatch(name.removeprefix(host).removeprefix("的")):
        return ("index", False, "") if host in material else None
    if not re.fullmatch(r"[\u3400-\u9fffa-z0-9_ -]{1,64}", name):
        return None
    # Require both ends of the assertion in the SAME quoted sentence. The
    # service name must agree with the current target's own heading.
    service = re.escape(name.removesuffix("服务")) + "服务"
    machine = re.escape(host) + "上?"
    verb = r"(?:现已|正在|目前|当前|已)?(?:部署|运行)"
    assertion = re.compile(
        rf"(?:{service}\s*{verb}(?:在|于)\s*{machine}|"
        rf"{machine}\s*{verb}(?:着|了)?\s*{service})[。.!！]?"
    )
    for proof, text in ((False, body), (True, evidence)):
        for sentence in re.findall(r"[^。！？!?\n]+[。！？!?]?", text):
            raw = sentence.strip()
            if assertion.fullmatch(ranking.normalize(raw)):
                return ("service", proof, raw)
    return None
