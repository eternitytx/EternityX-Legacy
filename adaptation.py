"""Local ranking trials and consent-bound team experience cards.

Callers own the transaction. Never publish the private note, its title, locator,
client, event id, links, metadata or an arbitrary substring of its body.
"""
import json
import math
import re
import time
from collections import defaultdict

import numpy as np

import agent_tools
import ranking
import sharing
from memory import digest, new_id, stamp

SCHEMA = """
CREATE TABLE IF NOT EXISTS adaptation_grants(
 id TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL,
 note TEXT NOT NULL, revision INTEGER NOT NULL, fingerprint TEXT NOT NULL,
 state TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS adaptation_once ON adaptation_grants(project,owner,note,revision)
 WHERE state IN ('pending','published');
CREATE TABLE IF NOT EXISTS adaptation_shares(
 id TEXT PRIMARY KEY, permission TEXT NOT NULL UNIQUE REFERENCES adaptation_grants(id) ON DELETE CASCADE,
 project TEXT NOT NULL, owner TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
 created TEXT NOT NULL, withdrawn TEXT);
CREATE INDEX IF NOT EXISTS adaptation_feed ON adaptation_shares(project,withdrawn);
CREATE TABLE IF NOT EXISTS adaptation_signals(
 project TEXT NOT NULL, owner TEXT NOT NULL, created TEXT NOT NULL,
 hits INTEGER, needs_review INTEGER, ms INTEGER);
CREATE INDEX IF NOT EXISTS adaptation_who ON adaptation_signals(project,owner);
CREATE TABLE IF NOT EXISTS adaptation_pairs(
 project TEXT NOT NULL, owner TEXT NOT NULL, positive TEXT NOT NULL, pos_rev INTEGER NOT NULL,
 negative TEXT NOT NULL, neg_rev INTEGER NOT NULL, lex REAL NOT NULL, sem REAL NOT NULL,
 PRIMARY KEY(project,owner,positive,negative));
CREATE TABLE IF NOT EXISTS adaptation_trials(
 id TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL, fingerprint TEXT NOT NULL,
 parent TEXT, weight REAL NOT NULL, state TEXT NOT NULL, report TEXT NOT NULL, created TEXT NOT NULL,
 UNIQUE(project,owner,fingerprint));
CREATE UNIQUE INDEX IF NOT EXISTS adaptation_live ON adaptation_trials(project,owner)
 WHERE state='active';
CREATE TABLE IF NOT EXISTS adaptation_history(
 project TEXT NOT NULL, owner TEXT NOT NULL, time TEXT NOT NULL,
 action TEXT NOT NULL, ref TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS adaptation_audit ON adaptation_history(project,owner);
CREATE TRIGGER IF NOT EXISTS adaptation_forget AFTER DELETE ON members BEGIN
 DELETE FROM adaptation_shares WHERE project=OLD.project AND owner=OLD.user;
 DELETE FROM adaptation_grants WHERE project=OLD.project AND owner=OLD.user;
 DELETE FROM adaptation_signals WHERE project=OLD.project AND owner=OLD.user;
 DELETE FROM adaptation_pairs WHERE project=OLD.project AND owner=OLD.user;
 DELETE FROM adaptation_trials WHERE project=OLD.project AND owner=OLD.user;
 DELETE FROM adaptation_history WHERE project=OLD.project AND owner=OLD.user;
END;
"""

_ID = re.compile("[a-f0-9]{32}")
_PRIVATE = """n.project=? AND n.owner=? AND n.scope='private' AND n.status='active'"""
# Closed vocabulary. Captures are used only as dictionary keys.
_ACTIONS = {s: s for s in ("备份", "升级", "迁移", "发布", "上线", "部署", "更新", "合并", "安装", "清理")}
_STEPS = {
    "做好备份": "做好备份", "保存备份": "保存备份",
    "保留备份": "保留备份", "备份数据": "备份数据", "验证备份": "验证备份",
    "检查备份": "检查备份", "校验备份": "校验备份", "恢复验证": "验证恢复流程",
    "验证恢复": "验证恢复流程", "进行恢复验证": "验证恢复流程",
    "验证备份可恢复": "验证备份可恢复", "确认备份可恢复": "确认备份可恢复",
    "测试": "执行测试", "运行测试": "执行测试", "执行测试": "执行测试",
    "跑测试": "执行测试", "回归测试": "执行回归测试", "检查配置": "检查配置",
    "核对版本": "核对版本", "检查版本": "检查版本", "验证": "验证",
    "准备回滚方案": "准备回滚方案", "验证回滚方案": "验证回滚方案",
    "清理缓存": "清理缓存", **_ACTIONS,
}
_STEPS["备份"] = "做好备份"
_RECIPE = re.compile(
    r"(?:(?:团队经验|通用经验|通用做法|操作规范|经验):)?"
    r"(?:(?P<action>[\u4e00-\u9fff]{2})(?P<when>前|后),?)?"
    r"(?:应当|应该|应|需要|必须)?(?:先)?(?P<step>[\u4e00-\u9fff]{2,14}?)"
    r"(?:,?(?:然后|再|并)(?P<next>[\u4e00-\u9fff]{2,14}))?[。.]?"
)


def _identity(db, actor, *, studio=True, public=False):
    who = actor["project"], actor["user"]
    allowed = ("studio",) if studio else ("studio", "read", "write")
    if actor.get("access") not in allowed or not (actor.get("private") or public) or not db.execute(
        "SELECT 1 FROM members WHERE project=? AND user=?", who
    ).fetchone():
        raise PermissionError("需要当前空间的私人授权")
    if actor.get("id") and not db.execute(
        """SELECT 1 FROM clients WHERE project=? AND user=? AND id=? AND access=?
           AND private=? AND (expires=0 OR expires>?)""",
        (*who, actor["id"], actor["access"], int(bool(actor.get("private"))), time.time()),
    ).fetchone():
        raise PermissionError("授权已失效")
    return who


def _audit(db, who, action, ref):
    db.execute("INSERT INTO adaptation_history VALUES(?,?,?,?,?)", (*who, stamp(), action, ref))


def _local_guard(db):
    sql = ""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_private'").fetchone():
        sql += """ AND NOT EXISTS (SELECT 1 FROM agent_private a WHERE a.note=n.id
                      AND a.owner=n.owner AND a.project=n.project)"""
    return sql


def _eligible(db):
    return _PRIVATE + _local_guard(db)


def _sources(db, who, note=None):
    sql = """SELECT n.id,n.title,n.body,n.revision FROM notes n WHERE """ + _eligible(db) + """
        AND n.kind='experience' AND NOT EXISTS (SELECT 1 FROM project_records p
            WHERE p.note=n.id AND p.revision=n.revision)"""
    if note:
        return db.execute(sql + " AND n.id=?", (*who, note))
    return db.execute(sql + " ORDER BY n.updated DESC,n.id DESC", who)


def _binding(who, uid, revision, title, body):
    return digest(json.dumps(["recipe-v1", *who, uid, revision, title, body]))


def _card(who, row):
    text = agent_tools.comparable(row["title"] + " " + row["body"])
    if len(text) > 340 or sharing.RESERVED.search(text) or agent_tools.sensitive(text):
        return None
    body = agent_tools.comparable(row["body"]).replace(" ", "")
    match = _RECIPE.fullmatch(body)
    if not match:
        return None
    action, when, step, following = match.groups()
    if action and action not in _ACTIONS or not (action or following):
        return None
    if step not in _STEPS or following and following not in _STEPS:
        return None
    phase = _ACTIONS[action] + when if action else ""
    title = phase + "的操作建议" if phase else "操作步骤"
    advice = _STEPS[step]
    if following:
        advice = "先" + advice + "，再" + _STEPS[following]
    advice = (phase + "，" if phase else "") + advice + "。"
    binding = _binding(who, row["id"], row["revision"], title, advice)
    return dict(id=row["id"], revision=row["revision"], title=title, body=advice, fingerprint=binding)


def _current(db, who, grant):
    row = _sources(db, who, grant["note"]).fetchone()
    card = _card(who, row) if row and row["revision"] == grant["revision"] else None
    if card and card["fingerprint"] == grant["fingerprint"]:
        return card
    return None


def _grant(db, who, p):
    row = _sources(db, who, p["id"]).fetchone()
    card = _preview(db, who, row) if row else None
    if not card or card["revision"] != p["revision"] or card["fingerprint"] != p["fingerprint"]:
        raise ValueError("授权对象已改变或不符合共享条件，请重新预览")
    prior = db.execute("""SELECT id FROM adaptation_grants WHERE project=? AND owner=?
        AND note=? AND revision=? AND state IN ('pending','published')""", (*who, p["id"], p["revision"])).fetchone()
    if prior:
        return dict(id=prior[0])
    # The optional agent tables may be installed after this module. Installing
    # this guard at first consent also handles protect/unprotect between ticks.
    if _local_guard(db):
        db.execute("""CREATE TRIGGER IF NOT EXISTS adaptation_protect AFTER INSERT ON agent_private
            BEGIN
                UPDATE adaptation_grants SET state='expired',
                    updated=strftime('%Y-%m-%dT%H:%M:%f+00:00','now')
                    WHERE project=NEW.project AND owner=NEW.owner AND note=NEW.note
                    AND state IN ('pending','published');
            END""")
    uid, now = new_id(), stamp()
    db.execute("INSERT INTO adaptation_grants VALUES(?,?,?,?,?,?,'pending',?,?)",
               (uid, *who, p["id"], p["revision"], _card(who, row)["fingerprint"], now, now))
    _audit(db, who, "grant", uid)
    return dict(id=uid)


def _publish(db, who, grant):
    card = _current(db, who, grant)
    if not card or grant["state"] not in ("pending", "published"):
        raise ValueError("预授权已失效")
    if grant["state"] == "published":
        return db.execute("SELECT id FROM adaptation_shares WHERE permission=?",
                          (grant["id"],)).fetchone()[0]
    uid, now = new_id(), stamp()
    db.execute("INSERT INTO adaptation_shares VALUES(?,?,?,?,?,?,?,NULL)",
               (uid, grant["id"], *who, card["title"], card["body"], now))
    db.execute("UPDATE adaptation_grants SET state='published',updated=? WHERE id=?", (now, grant["id"]))
    _audit(db, who, "share", uid)
    return uid


def _end(db, who, grant, state):
    now = stamp()
    db.execute("UPDATE adaptation_grants SET state=?,updated=? WHERE id=?", (state, now, grant["id"]))
    db.execute("UPDATE adaptation_shares SET withdrawn=? WHERE permission=? AND withdrawn IS NULL",
               (now, grant["id"]))
    _audit(db, who, state, grant["id"])


def _change(db, who, op, uid):
    field = "g.id" if op != "withdraw" else "s.id"
    grant = db.execute("""SELECT g.* FROM adaptation_grants g
        LEFT JOIN adaptation_shares s ON g.id=s.permission
        WHERE g.project=? AND g.owner=? AND """ + field + "=?", (*who, uid)).fetchone()
    if not grant:
        raise ValueError("授权或副本不可用")
    if op == "share":
        return dict(id=_publish(db, who, grant))
    if grant["state"] in ("pending", "published"):
        _end(db, who, grant, "withdrawn" if op == "withdraw" else "revoked")
    return dict(id=uid)


def published(db, actor):
    """Project-visible cards only. No private locators or grant fields."""
    project, user = _identity(db, actor, studio=False, public=True)
    # Check eligibility by metadata. Reading a team feed must not load someone
    # else's private text, even into this process's response-building code.
    rows = db.execute("""SELECT g.note,g.revision,g.fingerprint,s.owner,s.id AS copy,
        s.title,s.body,s.created AS shared_at FROM adaptation_shares s
        JOIN adaptation_grants g ON s.permission=g.id AND s.project=g.project AND s.owner=g.owner
        JOIN notes n ON n.id=g.note AND n.revision=g.revision AND n.owner=g.owner AND n.project=g.project
        WHERE s.project=? AND s.withdrawn IS NULL AND g.state='published'
        AND n.status='active' AND n.scope='private' AND n.kind='experience'"""
        + _local_guard(db) + " ORDER BY s.created DESC,s.id DESC", (project,))
    items = []
    for row in rows:
        if _binding((project, row["owner"]), row["note"], row["revision"],
                    row["title"], row["body"]) == row["fingerprint"]:
            items.append(dict(id=row["copy"], author=row["owner"], title=row["title"],
                              body=row["body"], created=row["shared_at"], mine=row["owner"] == user))
    return items


# Each note belongs to one fold for its entire lifetime, across edits and runs.
# Both members of a judged pair (and any linked query) must be in that fold.
def _fold(uid):
    return int(digest(uid)[0], 16) % 2


def _number(x, low, high):
    return type(x) in (int, float) and low <= x <= high and math.isfinite(x)


def observe(db, actor, stats):
    """Store bounded quality telemetry. Only reviewed score pairs can train."""
    who = _identity(db, actor, studio=False)
    if not isinstance(stats, dict):
        raise ValueError("需要质量统计")
    hits, weak, ms = (stats.get(k) for k in ("hits", "needs_review", "ms"))
    hits = hits if type(hits) is int and 0 <= hits <= 10000 else None
    weak = int(weak) if type(weak) is bool else None
    ms = round(ms) if _number(ms, 0, 3600000) else None
    if (hits, weak, ms) != (None, None, None):
        db.execute("INSERT INTO adaptation_signals VALUES(?,?,?,?,?,?)", (*who, stamp(), hits, weak, ms))
        db.execute("""DELETE FROM adaptation_signals WHERE rowid IN (
            SELECT rowid FROM adaptation_signals WHERE project=? AND owner=?
            ORDER BY rowid DESC LIMIT -1 OFFSET 512)""", who)
    if stats.get("reviewed") is not True or actor["access"] != "studio":
        return False
    a, b = stats.get("preferred"), stats.get("alternative")
    for item in (a, b):
        if not (isinstance(item, dict) and isinstance(item.get("id"), str)
                and _ID.fullmatch(item["id"]) and type(item.get("revision")) is int
                and 0 < item["revision"] < 2**63 and _number(item.get("lexical"), 0, 4)
                and _number(item.get("semantic"), -1, 1)):
            return False
        if not db.execute("SELECT 1 FROM notes n WHERE " + _eligible(db)
                          + " AND n.id=? AND n.revision=?", (*who, item["id"], item["revision"])).fetchone():
            return False
    if a["id"] == b["id"] or _fold(a["id"]) != _fold(b["id"]):
        return False
    db.execute("""DELETE FROM adaptation_pairs WHERE project=? AND owner=? AND positive=? AND negative=?""",
               (*who, b["id"], a["id"]))
    db.execute("INSERT OR REPLACE INTO adaptation_pairs VALUES(?,?,?,?,?,?,?,?)",
               (*who, a["id"], a["revision"], b["id"], b["revision"],
                a["lexical"] - b["lexical"], a["semantic"] - b["semantic"]))
    return True


def _reviewed(db, who):
    eligible = _eligible(db)
    return db.execute(f"""WITH visible AS (SELECT n.id,n.revision FROM notes n WHERE {eligible})
        SELECT p.* FROM adaptation_pairs p
        JOIN visible a ON a.id=p.positive AND a.revision=p.pos_rev
        JOIN visible b ON b.id=p.negative AND b.revision=p.neg_rev
        WHERE p.project=? AND p.owner=? ORDER BY p.positive,p.negative LIMIT 512""", (*who, *who))


def _linked(db, who):
    """Weak labels: retrieve the single author-linked note using the source title.
    The source is never a candidate. Only compare within one model and fold.
    """
    if not any(r[1] == "indexdb" for r in db.execute("PRAGMA database_list")):
        return
    if not db.execute("SELECT 1 FROM notes n WHERE " + _eligible(db)
                      + " AND n.related<>'[]' LIMIT 1", who).fetchone():
        return
    pools = defaultdict(dict)
    rows = db.execute("""SELECT n.id,n.title,n.body,n.revision,n.related,v.model,v.v
        FROM notes n JOIN indexdb.vectors v ON v.id=n.id AND v.rev=n.revision
        WHERE """ + _eligible(db) + """
        AND NOT EXISTS(SELECT 1 FROM project_records p WHERE p.note=n.id AND p.revision=n.revision)
        ORDER BY (n.related<>'[]') DESC,n.updated DESC,n.id LIMIT 192""", who)
    for r in rows:
        count = 1 + sum(1 for _ in ranking.fragments(r["title"], r["body"]))
        if not r["v"] or len(r["v"]) % (count * 4):
            continue
        vectors = np.frombuffer(r["v"], dtype="<f4").reshape(count, -1)
        if not np.isfinite(vectors).all():
            continue
        key = _fold(r["id"]), r["model"], vectors.shape[1]
        pools[key][r["id"]] = (r, vectors, ranking.terms(r["title"] + " " + r["body"]))
    for (fold, model, _), pool in pools.items():
        for uid, (note, vectors, _) in pool.items():
            links = json.loads(note["related"])
            words = ranking.terms(note["title"])
            if len(links) != 1 or links[0] == uid or links[0] not in pool or not words:
                continue
            target = links[0]
            scores = {}
            for other, (row, matrix, tokens) in pool.items():
                if other == uid:
                    continue
                lex = len(tokens & words) / len(words)
                sim = float(np.max(np.einsum("ij,j->i", matrix[1:], vectors[0])))
                scores[other] = (lex, sim, row["revision"])
            if len(scores) < 2:
                continue
            # Freeze the hardest baseline competitor before comparing weights.
            rival = max((k for k in scores if k != target), key=lambda k: (sum(scores[k][:2]), k))
            pos, neg = scores[target], scores[rival]
            yield fold, (uid, note["revision"], target, pos[2], rival, neg[2], model), (
                pos[0] - neg[0], pos[1] - neg[1]
            )


_MIN = 6


def _samples(db, who):
    folds = [[], []]
    for r in _reviewed(db, who):
        key = r["positive"], r["pos_rev"], r["negative"], r["neg_rev"]
        folds[_fold(key[0])].append((key, (r["lex"], r["sem"])))
    # Never dilute explicit human assessments with proxy judgements.
    if any(folds):
        return "reviewed", folds
    for fold, key, scores in _linked(db, who):
        folds[fold].append((key, scores))
    return "links", folds


def _win(pair, weight):
    lex, sem = pair
    margin = lex + weight * sem
    return .5 if abs(margin) < 1e-7 else float(margin > 0)


def _metric(samples, weight):
    return sum(_win(pair, weight) for _, pair in samples) / len(samples) if samples else 0.


def _live(db, who):
    return db.execute("""SELECT id,weight,parent FROM adaptation_trials
        WHERE project=? AND owner=? AND state='active'""", who).fetchone()


def tune(db, actor):
    """A retrieval hint only. Never override caller-side access or evidence checks."""
    default = dict(semantic_weight=1.0, trial=None)
    if not actor.get("private") or not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='adaptation_trials' AND type='table'"
    ).fetchone():
        return default
    live = _live(db, _identity(db, actor, studio=False))
    return dict(semantic_weight=live["weight"], trial=live["id"]) if live else default


def automatic_weight(db, actor):
    """Only a confirmed trial with still-current, explicitly reviewed pairs can reorder a hook."""
    plan = tune(db, actor)
    if not plan["trial"]:
        return 1.
    who = actor["project"], actor["user"]
    row = db.execute("""SELECT * FROM adaptation_trials WHERE id=? AND project=? AND owner=?
                        AND state='active'""", (plan["trial"], *who)).fetchone()
    if not row or not .75 <= row["weight"] <= 1.25:
        return 1.
    report = json.loads(row["report"])
    if report["source"] != "reviewed" or report["regressions"] or report["after"] - report["before"] < .05:
        return 1.
    folds = [[], []]
    for pair in _reviewed(db, who):
        key = pair["positive"], pair["pos_rev"], pair["negative"], pair["neg_rev"]
        folds[_fold(key[0])].append((key, (pair["lex"], pair["sem"])))
    expected = digest(json.dumps(["pair-v1", "reviewed", row["parent"], report["baseline"], *folds]))
    return row["weight"] if row["fingerprint"] == expected else 1.


def _experiment(db, who):
    live = _live(db, who)
    base, parent = (live["weight"], live["id"]) if live else (1., None)
    source, (train, holdout) = _samples(db, who)
    fingerprint = digest(json.dumps(["pair-v1", source, parent, base, train, holdout]))
    # The holdout does not participate in fitting, tie-breaking or grid selection.
    grid = [base, .75, .9, 1., 1.1, 1.25]
    chosen = max(grid, key=lambda w: (_metric(train, w), -abs(w - base)))
    report = dict(source=source, baseline=base, train=len(train), holdout=len(holdout),
                  train_before=_metric(train, base), train_after=_metric(train, chosen),
                  before=_metric(holdout, base), after=_metric(holdout, chosen),
                  regressions=sum(_win(p, chosen) < _win(p, base) for _, p in holdout))
    if min(len({key[0] for key, _ in fold}) for fold in (train, holdout)) < _MIN:
        state = "insufficient"
    elif (report["train_after"] > report["train_before"] and
          report["after"] - report["before"] >= .05 and not report["regressions"]):
        state = "ready"
    else:
        state = "rejected"
    return fingerprint, parent, chosen, state, report


def _trial(row):
    return dict(id=row["id"], state=row["state"], semantic_weight=row["weight"],
                created=row["created"], **json.loads(row["report"]))


def _evaluate(db, who, confirm=None):
    fingerprint, parent, chosen, state, report = _experiment(db, who)
    row = db.execute("""SELECT * FROM adaptation_trials
        WHERE project=? AND owner=? AND fingerprint=?""", (*who, fingerprint)).fetchone()
    if confirm:
        if (not row or row["id"] != confirm or row["state"] != "ready"
                or state != "ready" or row["weight"] != chosen):
            raise ValueError("实验过期或复核未通过，请重新评估")
        if parent:
            db.execute("UPDATE adaptation_trials SET state='previous' WHERE id=?", (parent,))
        db.execute("UPDATE adaptation_trials SET state='active' WHERE id=?", (confirm,))
        _audit(db, who, "activate", confirm)
        return dict(id=confirm, state="active", semantic_weight=chosen)
    if row:
        return _trial(row)
    uid = new_id()
    db.execute("""UPDATE adaptation_trials SET state='expired'
        WHERE project=? AND owner=? AND state='ready'""", who)
    db.execute("INSERT INTO adaptation_trials VALUES(?,?,?,?,?,?,?,?,?)",
               (uid, *who, fingerprint, parent, chosen, state, json.dumps(report), stamp()))
    _audit(db, who, "evaluate", uid)
    return dict(id=uid, state=state, semantic_weight=chosen, **report)


def _rollback(db, who, uid):
    live = _live(db, who)
    if not live or live["id"] != uid:
        raise ValueError("当前策略已改变")
    db.execute("UPDATE adaptation_trials SET state='rolled_back' WHERE id=?", (uid,))
    if live["parent"]:
        db.execute("""UPDATE adaptation_trials SET state='active'
            WHERE project=? AND owner=? AND id=? AND state='previous'""", (*who, live["parent"]))
    _audit(db, who, "rollback", uid)
    return dict(id=uid, state="rolled_back")


def _preview(db, who, row):
    card = _card(who, row)
    if card:
        # An old consent request cannot recreate a withdrawn or revoked copy.
        last = db.execute("""SELECT id FROM adaptation_grants WHERE project=? AND owner=?
            AND note=? AND state NOT IN ('pending','published') ORDER BY rowid DESC LIMIT 1""",
            (*who, row["id"])).fetchone()
        card["fingerprint"] = digest(card["fingerprint"] + (last[0] if last else ""))
    return card


def _overview(db, actor, who):
    trials = [_trial(r) for r in db.execute("""SELECT * FROM adaptation_trials
        WHERE project=? AND owner=? ORDER BY rowid DESC LIMIT 20""", who)]
    grants = []
    for r in db.execute("""SELECT * FROM adaptation_grants WHERE project=? AND owner=?
        ORDER BY rowid DESC""", who):
        state = r["state"]
        if state in ("pending", "published") and not _current(db, who, r):
            state = "expired"
        grants.append(dict(id=r["id"], note=r["note"], revision=r["revision"],
                           state=state, updated=r["updated"]))
    history = [dict(r) for r in db.execute("""SELECT time,action,ref FROM adaptation_history
        WHERE project=? AND owner=? ORDER BY rowid DESC LIMIT 50""", who)]
    signals = dict(db.execute("""SELECT count(*) samples,avg(hits) hits,avg(needs_review) weak,
        avg(ms) ms FROM adaptation_signals WHERE project=? AND owner=?""", who).fetchone())
    candidates = []
    for r in _sources(db, who):
        card = _preview(db, who, r)
        if card:
            candidates.append(card)
    return dict(trials=trials, policy=tune(db, actor), history=history, shares=published(db, actor),
                grants=grants, candidates=candidates, quality=signals)


def tick(db, actor):
    who = _identity(db, actor)
    changes = []
    for grant in db.execute("""SELECT * FROM adaptation_grants WHERE project=? AND owner=?
        AND state IN ('pending','published')""", who).fetchall():
        if not _current(db, who, grant):
            _end(db, who, grant, "expired")
        elif grant["state"] == "pending":
            changes.append(_publish(db, who, grant))
    return dict(shared=changes, trial=_evaluate(db, who))


def handle(db, actor, payload):
    who = _identity(db, actor)
    if type(payload) is not dict or type(payload.get("op")) is not str:
        raise ValueError("需要管家操作")
    prefix, _, op = payload["op"].partition(".")
    fields = set(payload) - {"op"}
    if prefix != "adaptation":
        raise ValueError("操作无效")
    if op == "overview" and not fields:
        return _overview(db, actor, who)
    if op == "evaluate" and not fields:
        return _evaluate(db, who)
    uid = payload.get("id")
    if type(uid) is not str or not _ID.fullmatch(uid):
        raise ValueError("需要有效标识")
    if op == "evaluate" and fields == {"id", "confirm"} and payload["confirm"] is True:
        return _evaluate(db, who, uid)
    if op == "grant" and fields == {"id", "revision", "fingerprint", "confirm"}:
        if (type(payload["revision"]) is int and payload["revision"] > 0
                and payload["confirm"] is True and type(payload["fingerprint"]) is str):
            return _grant(db, who, payload)
    if fields == {"id"}:
        if op in ("revoke", "share", "withdraw"):
            return _change(db, who, op, uid)
        if op == "rollback":
            return _rollback(db, who, uid)
    raise ValueError("请检查操作、字段及确认状态")
