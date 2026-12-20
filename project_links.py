"""Owner-local project clues. Every association is a proposal until reviewed."""
from collections import defaultdict
from hashlib import sha256
import json
import re

import evolution
import project_evidence
from ranking import normalize

# Only bounded, distinctive codes or an actual alias declaration. Similarity
# to a title, a generic verb, or proximity in time is insufficient on its own.
_ALIAS = re.compile(
    r"(?:又称|别名|简称|也叫|曾用名|项目代号|内部代号|代号|仓库名|英文名)"
    r"(?:是|为|叫做)?[\s:：=「《“(]*([\w.-]{2,32})(?=[\s,，。;；、」》”)!！]|$)"
)
_CODE = re.compile(
    r"(?<![a-zA-Z0-9_-])(?:[A-Za-z][a-zA-Z0-9]{1,20}(?:[-_][A-Za-z0-9]{2,20})+"
    r"|[A-Za-z]{2,12}\d{2,10}|[A-Z][a-z]+(?:[A-Z][a-z]{2,})+)(?![a-zA-Z0-9_-])"
)
_EXCLUDE = re.compile(r"不属于|不是.{0,16}项目|与.{0,24}无关|并非|无关|否认|取消关联|排除|勿关联|不要关联|"
                      r"不是别名|不是代号|别名作废|废弃代号|对比|比较|备选|仅举例|可能|假设|假如|[?？]")


def _text(row):
    # Branch names constrain scope. Their slugs are never project codes or aliases.
    return evolution._BRANCH.sub(" ", row["title"] + "\n" + row["body"])


def _codes(text):
    for word in _CODE.findall(text):
        key = word.casefold()
        if (key not in evolution._GENERIC and not re.fullmatch(r"(?:test|build|version|release)[_-]?\d+", key)
                and not all(p in evolution._GENERIC or p.isdigit() for p in re.split("[-_]", key))):
            yield re.sub("[-_]", "", key)


def _alias_keys(row):
    for name in _ALIAS.findall(_text(row)):
        key = normalize(name)
        if not (key.isdigit() or key in evolution._GENERIC or evolution._GENERIC_CN.fullmatch(key)):
            yield key


def _pairs(db, who, anchors, candidates, hints):
    """Only local, current two-source tasks may suggest an association."""
    related, excluded = defaultdict(list), set()
    if not project_evidence.has_table(db, "managed_tasks"):
        return related, excluded
    import agent_tools
    import automation_policy
    import managed_learning

    version = automation_policy.generation(db, who)
    tasks = db.execute("""SELECT t.*,a.note AS a,a.revision AS ar,b.note AS b,b.revision AS br
        FROM managed_tasks t
        JOIN managed_refs a ON a.job=t.job AND a.position=0
        JOIN managed_refs b ON b.job=t.job AND b.position=1
        WHERE t.project=? AND t.owner=? AND t.provider='local'
          AND t.route IN ('related','duplicate')
          AND ((t.generation=? AND (t.state IN ('pending','accepted')
                OR (t.state='done' AND t.route='related'))) OR t.state IN ('rejected','undone'))""", (*who, version))
    for task in tasks:
        a, b, ar, br = task["a"], task["b"], task["ar"], task["br"]
        if b in anchors:
            a, b, ar, br = b, a, br, ar
        if (a not in anchors or b not in candidates or anchors[a]["revision"] != ar
                or candidates[b]["revision"] != br):
            continue
        if task["state"] in ("rejected", "undone"):
            excluded.add((a, b))
            continue
        try:
            # No cloud provider is eligible. The local guard rechecks the
            # generation, private exclusions and the exact two event IDs.
            current, _, _ = managed_learning._inputs(db, who, None, task, hints=hints)
        except agent_tools.Obsolete:
            continue
        if len(current) == 2 and evolution.reviewable(db, who, current):
            related[b].append(a)
    return related, excluded


def _branch(row):
    return row["formal_branch"] if "formal_branch" in row.keys() else project_evidence.branch_of(row)


def proposals(db, who, rows, hints):
    """Join strong named anchors to unnamed evidence, never to another guess."""
    anchors = {}
    candidates = {}
    aliases, codes, inbound = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in rows:
        text = row["title"] + "\n" + row["body"]
        if (row["kind"] in ("entity", "preference") or _EXCLUDE.search(text)
                or evolution._ATTRIBUTION.search(text) or _branch(row) is None):
            continue
        if row["strength"] == 3 and row["decision"] != "reject":
            anchors[row["id"]] = row
            for ref in json.loads(row["related"]):
                inbound[ref].append(row)
            for key in _alias_keys(row):
                aliases[key].append(row)
            for key in set(_codes(_text(row))):
                codes[key].append(row)
        elif row["strength"] < 3:
            candidates[row["id"]] = row
    if not anchors or not candidates:
        return {}
    managed, excluded = _pairs(db, who, anchors, candidates, hints)
    probes = [(name, re.compile(r"(?<![a-z0-9_-])" + re.escape(name) + r"(?![a-z0-9_-])"), sources)
              for name, sources in aliases.items()]
    matches = {}
    for uid, row in candidates.items():
        options = {}
        branch = _branch(row)

        def offer(source, reason, alias=""):
            if (source is None or (source["id"], uid) in excluded
                    or _branch(source) != branch):
                return
            options.setdefault(source["topic"], (source, reason, alias))

        for other in json.loads(row["related"]):
            offer(anchors.get(other), "原记录直接引用具名项目")
        for source in inbound[uid]:
            offer(source, "具名项目直接引用本条记录")
        text = normalize(_text(row))
        for alias, probe, sources in probes:
            if probe.search(text):
                for source in sources:
                    offer(source, "命中具名记录中的别名或代号", alias)
        for code in sorted(set(_codes(_text(row)))):
            for source in codes.get(code, ()):
                offer(source, "跨记录出现相同的专有标识")
        for other in managed[uid]:
            offer(anchors.get(other), "本地整理发现相关修订")
        if len(options) != 1:
            continue
        key, (source, reason, alias) = next(iter(options.items()))
        reference = dict(id=source["id"], revision=source["revision"], updated=source["updated"])
        binding = sha256(json.dumps([who, uid, row["revision"], normalize(key), branch, reference, reason]).encode()).hexdigest()
        matches[uid] = dict(topic=source["topic"], reason=reason, support=reference, binding=binding, alias=alias)
    return matches


# Historical note types are unreliable. Only explicit software scope can
# qualify an entity or preference. Never infer a person's role or device.
_UNSCOPED = re.compile(
    r"设备|主机|电脑|手机|路由器|服务器|耳机|笔记本|平板|手表|序列号|机型|个人|人物|人员|"
    r"全局|通用偏好|所有项目|其他项目|所有场景|所有对话|对所有|跨项目|一律|不局限|仅供参考|"
    r"适用于所有|\b(?:device|laptop|phone|macbook|iphone|ipad|owner|person)\b", re.I
)
_SOFTWARE = re.compile(r"系统|服务|软件|平台|应用|看板|门户|网站|工作流|知识库|工具包|模块|组件|接口|前端|后端")
_SCOPE = re.compile(r"(?:^|[。；;，,\n])\s*(?:仅限|仅用于|仅适用于|适用范围|项目范围|所属项目|针对|项目名?)"
                    r"\s*[：:=]?\s*([\w.+ -]{2,60})(?=[。；;，,\n]|$)")
_WORK = re.compile(r"仓库|构建|联调|开发|回归|测试|部署|提交|实现|接口|验收|模块|版本|上线|架构|交接|服务|配置|发布")


def _clean(row):
    text = row["title"] + "\n" + row["body"]
    return not (_EXCLUDE.search(text) or evolution._ATTRIBUTION.search(text)
                or _UNSCOPED.search(text) or _branch(row) is None)


def _software_scope(row, topic):
    text = _text(row)
    scopes = {s.strip() for s in _SCOPE.findall(text)}
    if scopes and scopes != {topic}:
        return False
    if row["kind"] == "entity":
        return bool(scopes and _SOFTWARE.search(row["title"]))
    if row["kind"] == "preference":
        return bool(scopes and re.search("偏好|默认|优先|习惯|固定|使用", row["body"]))
    return True


def _origin_keys(db, who, ids):
    if not ids or not project_evidence.has_table(db, "memory_events"):
        return {}
    return {uid: {x for x in (event, batch) if x} for uid, event, batch in db.execute(
        """SELECT e.note,e.source_event,e.batch FROM memory_events e JOIN notes n
           ON e.note=n.id AND e.revision=n.revision WHERE e.project=? AND e.owner=?
           AND n.project=e.project AND n.owner=e.owner AND (e.source_event<>'' OR e.batch<>'')
           AND e.note IN (SELECT value FROM json_each(?))""", (*who, json.dumps(sorted(ids))))}


def _pair_material(row):
    topic, text = row["topic"], _text(row)
    if (row["strength"] != 2 or not _clean(row) or row["kind"] == "preference"
            or topic not in text or not _WORK.search(text)):
        return None
    scopes = {s.strip() for s in _SCOPE.findall(text)}
    if scopes and scopes != {topic}:
        return None
    if row["kind"] == "entity" and not _SOFTWARE.search(row["title"]):
        return None
    title, body = [re.sub(r"[\W_]+", "", normalize(evolution._BRANCH.sub("", row[k])))
                   for k in ("title", "body")]
    body = body.removeprefix(title)
    if not title or not body:
        return None
    return title, body, set(_codes(text)), set(_alias_keys(row))


def extend(db, who, rows, hints, groups, pairs, prior):
    """Suggest only after two current project members passed corroboration.
    Never use a suggestion to generate another suggestion in the same pass.
    """
    lookup = {r["id"]: r for r in rows}
    active = {l["id"] for g in groups for l in g["links"]
              if (l["state"] in ("auto", "accept") and not l["binding"]) or l["direct"]}
    material = {uid: _pair_material(lookup[uid]) for uid in active if uid in lookup}
    origins = _origin_keys(db, who, [uid for uid, item in material.items() if item])
    anchors, options = {}, defaultdict(list)
    for left, right in pairs:
        a, b = material.get(left), material.get(right)
        if not a or not b or a[0] == b[0] or a[1] == b[1] or origins.get(left, set()) & origins.get(right, set()):
            continue
        x, y = lookup[left], lookup[right]
        if x["topic"] != y["topic"] or _branch(x) != _branch(y):
            continue
        key = x["topic"], _branch(x)
        anchors.update({left: x, right: y})
        options[key].append((sorted((left, right)), a[2] & b[2], a[3] & b[3]))
    if not options:
        return
    candidates = {r["id"]: r for r in rows if r["id"] not in active and r["id"] not in prior
                  and r["strength"] < 3 and r["decision"] != "accept" and _clean(r)}
    if not candidates:
        return
    _, excluded = _pairs(db, who, anchors, candidates, hints)
    by_topic = {g["topic"]: g for g in groups}
    inbound = {uid: set(json.loads(row["related"])) for uid, row in anchors.items()}
    for uid, row in candidates.items():
        text, branch = _text(row), _branch(row)
        refs, codes = set(json.loads(row["related"])), set(_codes(text))
        matches = {}
        scopes = {s.strip() for s in _SCOPE.findall(text)}
        named = {name for name in by_topic if len(name) >= 4 and name in text}
        for (topic, scope), supports in options.items():
            if (branch != scope or (row["topic"] and row["topic"] != topic)
                    or named - {topic} or not _software_scope(row, topic)):
                continue
            for ids, shared_codes, aliases in supports:
                if topic in matches and not row["decision"].startswith("accept:"):
                    break
                if any((other, uid) in excluded for other in ids):
                    continue
                if refs.intersection(ids) or any(uid in inbound[i] for i in ids):
                    clue = "明确引用"
                elif shared_codes & codes:
                    clue = "共同专有标识"
                elif any(re.search(r"(?<![a-z0-9_-])" + re.escape(k) + r"(?![a-z0-9_-])", normalize(text))
                         for k in aliases):
                    clue = "共同代号"
                elif topic in scopes and len(topic) >= 4 and _SOFTWARE.search(topic):
                    clue = "明确限定项目范围"
                else:
                    continue
                sources = [dict(id=i, revision=anchors[i]["revision"], updated=anchors[i]["updated"]) for i in ids]
                binding = sha256(json.dumps([who, uid, row["revision"], topic, branch, sources, clue]).encode()).hexdigest()
                if topic not in matches or row["decision"] == "accept:" + binding:
                    matches[topic] = sources, binding, clue
        if len(matches) != 1:
            continue
        topic, (sources, binding, clue) = next(iter(matches.items()))
        state = "accept" if row["decision"] == "accept:" + binding else (
            "reject" if row["decision"] == "reject" else "pending")
        group = by_topic[topic]
        link = dict(id=uid, revision=row["revision"], title=row["title"], updated=row["updated"],
                    facet=row["facet"] or "背景与资料", state=state, client=row["client"],
                    branch=branch, direct="", support=sources[0], anchors=sources,
                    alias="", binding=binding, reason="两条生效记录相互佐证，" + clue)
        group["links"] = [l for l in group["links"] if l["id"] != uid] + [link]
