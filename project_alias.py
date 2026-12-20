"""Read-through aliases grounded in live, explicitly confirmed first-party facts."""

import re

import automation_policy as policy
import project_evidence
import project_identity
from ranking import normalize

_NAME = r"[\w.-]{2,36}?"
_FORWARD = re.compile(rf"({_NAME})项目的?(?:简称|别名|也叫|又称|代号)(?:是|为)?[「“]?({_NAME})[」”]?")
_REVERSE = re.compile(rf"[「“]?({_NAME})[」”]?(?:就是|是|为)({_NAME})项目的?(?:简称|别名|代号)")
_UNSAFE = re.compile(r"不是|并非|禁止|不要|假如|假设|曾经|取消|可能|之前|原来|作废|改为|打算|误称|据说|计划|如果|不再|好像|暂定|候选|建议|比如|例如")


def declaration(body):
    text = body.strip().rstrip("。！!")
    if _UNSAFE.search(text):
        return None
    if m := _FORWARD.fullmatch(text):
        topic, alias = m.groups()
    elif m := _REVERSE.fullmatch(text):
        alias, topic = m.groups()
    else:
        return None
    if (not project_identity.key(alias) or not project_identity.key(topic)
            or normalize(topic) == normalize(alias)):
        return None
    return topic, normalize(alias)


def _sources(db, actor, label):
    """Never use free text from imported notes, tools, assistant suggestions or revoked sources."""
    if not actor["private"] or not project_evidence.has_table(db, "learn_events"):
        return
    from adapters.recall.learning import analyze
    import automatic
    import evolution

    who = actor["project"], actor["user"]
    # Index lookup by owner and a small set of fact revisions. Only exact literal declarations qualify.
    rows = db.execute("""SELECT n.*,e.client AS device,e.evidence FROM learn_events e
        JOIN notes n ON n.id=e.note AND n.revision=e.applied_revision AND n.owner=e.owner AND n.project=e.project
        WHERE e.project=? AND e.owner=? AND e.origin='user' AND e.channel IN ('codex','hermes')
          AND e.op IN ('confirm','remember') AND e.status IN ('added','updated') AND e.kind='fact'
          AND n.kind='fact' AND n.status='active' AND n.scope='private' AND n.body=e.body AND e.conflict=0
          AND instr(lower(n.body),?)>0
          AND NOT EXISTS(SELECT 1 FROM discovery_index d WHERE d.note=n.id AND d.decision='reject')
          AND NOT EXISTS(SELECT 1 FROM project_records p WHERE p.note=n.id AND p.revision=n.revision)
        ORDER BY e.received DESC,e.id""", (*who, label))
    hidden = None
    for row in rows:
        pair = declaration(row["body"])
        if not pair or pair[1] != label or not policy.paired(db, who, row["device"]):
            continue
        if hidden is None:
            hidden = automatic.projection_exclusions(db, actor) | {
                uid for uid, value in evolution.hints(db, actor).items() if value <= 0}
        if row["id"] in hidden or project_evidence.branch_of(row) != "" or not automatic.may_inject(row, None):
            continue
        check = analyze("user", row["evidence"])
        if check and check["op"] in ("confirm", "remember") and check["body"] == row["body"]:
            yield pair[0], (row["id"], row["revision"])


def resolve(db, actor, name):
    if not name or not project_identity.key(name):
        return None
    found = None
    for topic, ref in _sources(db, actor, normalize(name)):
        if found and normalize(found[0]) != normalize(topic):
            return "", None
        if not found:
            found = topic, ref
    return found


def live(db, actor, reference):
    if (not isinstance(reference, list) or len(reference) != 2 or
            not isinstance(reference[0], str) or type(reference[1]) is not int):
        return False
    row = db.execute("""SELECT body FROM notes WHERE id=? AND revision=? AND project=? AND owner=?
                         AND scope='private' AND status='active'""",
                     (*reference, actor["project"], actor["user"])).fetchone()
    if not row or not (pair := declaration(row[0])):
        return False
    match = resolve(db, actor, pair[1])
    return bool(match and match[1] == tuple(reference))
