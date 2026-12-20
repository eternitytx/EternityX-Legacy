"""Route new personal evidence to explicitly approved spaces by reference.

A rule is a personal address, never a sharing/reading/model grant. References
have no text, vector or authority of their own. Only the owner's Studio sees
them, after validating the original live revision again in its read snapshot.
"""
from collections import defaultdict
import time
import uuid

from ranking import normalize

SCHEMA = """
CREATE TABLE IF NOT EXISTS filing_rules(
    id TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL, topic TEXT NOT NULL,
    target TEXT NOT NULL CHECK(target<>project), since INTEGER NOT NULL, cursor INTEGER NOT NULL,
    UNIQUE(project,owner,topic)
);
CREATE INDEX IF NOT EXISTS filing_inbox ON filing_rules(target,owner);
CREATE TABLE IF NOT EXISTS filing_links(
    rule TEXT NOT NULL, event TEXT NOT NULL UNIQUE, note TEXT PRIMARY KEY,
    revision INTEGER NOT NULL, binding TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS filing_rule ON filing_links(rule);
CREATE TRIGGER IF NOT EXISTS filing_revoke AFTER DELETE ON filing_rules BEGIN
    DELETE FROM filing_links WHERE rule=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS filing_departure AFTER DELETE ON members BEGIN
    DELETE FROM filing_rules WHERE owner=OLD.user AND OLD.project IN (project,target);
END;
CREATE TRIGGER IF NOT EXISTS filing_membership_change AFTER UPDATE OF user,project,role ON members
WHEN OLD.user<>NEW.user OR OLD.project<>NEW.project OR OLD.role<>NEW.role BEGIN
    DELETE FROM filing_rules WHERE owner=OLD.user AND OLD.project IN (project,target);
END;
CREATE TRIGGER IF NOT EXISTS filing_pause AFTER INSERT ON automation_modes
WHEN NEW.mode='paused' BEGIN
    DELETE FROM filing_rules WHERE owner=NEW.owner AND NEW.project IN (project,target);
END;
CREATE TRIGGER IF NOT EXISTS filing_stop AFTER UPDATE OF mode ON automation_modes
WHEN NEW.mode='paused' BEGIN
    DELETE FROM filing_rules WHERE owner=NEW.owner AND NEW.project IN (project,target);
END;
CREATE TRIGGER IF NOT EXISTS filing_revision AFTER UPDATE ON notes BEGIN
    DELETE FROM filing_links WHERE note=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS filing_delete AFTER DELETE ON notes BEGIN
    DELETE FROM filing_links WHERE note=OLD.id;
END;
"""

# Installed after the learning service creates its tables. A revoked source
# must not revive an old destination when the same client is paired again.
LEARNING_SCHEMA = """
CREATE TRIGGER IF NOT EXISTS filing_forget_client AFTER DELETE ON clients
WHEN OLD.access='write' BEGIN
    DELETE FROM filing_links WHERE event IN (SELECT id FROM memory_events WHERE client=OLD.id);
END;
CREATE TRIGGER IF NOT EXISTS filing_unpair AFTER DELETE ON learn_installations BEGIN
    DELETE FROM filing_links WHERE event IN (SELECT id FROM memory_events WHERE client=OLD.client);
END;
CREATE TRIGGER IF NOT EXISTS filing_repair AFTER UPDATE OF verifier,paused ON learn_installations
WHEN OLD.verifier<>NEW.verifier OR NEW.paused<>0 BEGIN
    DELETE FROM filing_links WHERE event IN (SELECT id FROM memory_events WHERE client=OLD.client);
END;
CREATE TRIGGER IF NOT EXISTS filing_capture_off AFTER UPDATE OF enabled ON learn_settings
WHEN NEW.enabled=0 BEGIN
    DELETE FROM filing_links WHERE rule IN
        (SELECT id FROM filing_rules WHERE project=OLD.project AND owner=OLD.owner);
END;
CREATE TRIGGER IF NOT EXISTS filing_binding_off AFTER UPDATE OF enabled,device,channel ON learn_clients
WHEN NEW.enabled=0 OR OLD.device<>NEW.device OR OLD.channel<>NEW.channel BEGIN
    DELETE FROM filing_links WHERE event IN (SELECT id FROM memory_events WHERE client=OLD.client);
END;
CREATE TRIGGER IF NOT EXISTS filing_protected AFTER INSERT ON agent_private BEGIN
    DELETE FROM filing_links WHERE note=NEW.note;
END;
"""


def destinations(db, who):
    """Select membership and policy before any comparison with note contents."""
    return [r[0] for r in db.execute("""
        SELECT m.project FROM members m
        LEFT JOIN automation_modes a ON m.project=a.project AND m.user=a.owner
        WHERE m.user=? AND m.project<>? AND coalesce(a.mode,'legacy')<>'paused'
          AND EXISTS (SELECT 1 FROM members WHERE project=? AND user=m.user)
        ORDER BY m.project""", (who[1], who[0], who[0]))]


def topics(db, who, encoder):
    """Reuse live project evidence for *choices*, never as proof for a future filing."""
    import automatic
    import project_discovery
    import project_evidence

    actor = dict(project=who[0], user=who[1], access="studio", private=True)
    scope = project_evidence.visible_scope(db, actor)
    gate, clause, params, _ = scope
    hidden = {r[0] for r in db.execute(
        "SELECT note FROM agent_private WHERE project=? AND owner=?", who)}
    names = {rec["topic"] for row, rec, disputed in project_evidence.formal_pool(db, scope)
             if not disputed and row["id"] not in hidden}
    # Do not compute all weak alias proposals on every dashboard refresh.
    # Only directly named or already corroborated groups can be selected.
    if project_discovery.enabled(db, who):
        candidates = defaultdict(list)
        sql = """SELECT n.*,d.topic,d.strength,d.decision FROM discovery_index d
            JOIN notes n ON n.id=d.note AND n.revision=d.revision AND n.project=d.project AND n.owner=d.owner
            WHERE d.topic<>'' AND d.decision IN ('','accept') AND (d.strength>=2 OR d.decision='accept')
              AND NOT EXISTS (SELECT 1 FROM project_records p WHERE p.note=n.id AND p.revision=n.revision)
              AND """ + clause + " ORDER BY n.updated DESC,n.id"
        for row in db.execute(sql, params):
            if (row["id"] in hidden or not automatic.may_inject(row, None)
                    or automatic._TENTATIVE.search(row["title"] + "\n" + row["body"])
                    or gate._disputed(row, {})):
                continue
            if row["strength"] == 3 or row["decision"] == "accept":
                names.add(row["topic"])
            elif project_evidence.branch_of(row) == "":
                candidates[row["topic"]].append(row)
        for topic, rows in candidates.items():
            if topic not in names and project_discovery.corroborated(db, rows, encoder):
                names.add(topic)
    # Preserve the spelling in Studio and refuse ambiguous normalized labels.
    labels = {}
    for name in names:
        key = normalize(name)
        labels[key] = None if key in labels else name
    return sorted(n for n in labels.values() if n and len(n) <= 120)


def options(db, who, encoder):
    targets = destinations(db, who)
    rules = [dict(r) for r in db.execute(
        "SELECT id,topic,target FROM filing_rules WHERE project=? AND owner=? ORDER BY topic", who)
        if r["target"] in targets]
    return dict(targets=targets, topics=topics(db, who, encoder) if targets else [], rules=rules)


def authorize(db, who, topic, target, options):
    import automation_policy as policy
    import learn_store

    if target not in destinations(db, who) or policy.mode(db, who) not in ("local", "managed"):
        raise PermissionError("归库空间不可用。")
    if topic not in options["topics"] or any(
        normalize(rule["topic"]) == normalize(topic) for rule in options["rules"]
    ):
        raise learn_store.Stale("项目已变化，请重新核对。")
    if not db.execute("""
        INSERT OR IGNORE INTO filing_rules
        SELECT ?,?,?,?,?,?,coalesce(max(seq),0) FROM memory_events""",
        (uuid.uuid4().hex, *who, topic, target, int(time.time()))).rowcount:
        raise learn_store.Stale("该项目已有归库规则，请先撤销原规则。")


def revoke(db, who, uid):
    import learn_store

    if not db.execute("DELETE FROM filing_rules WHERE project=? AND owner=? AND id=?",
                      (*who, uid)).rowcount:
        raise learn_store.Stale("规则已变化，请刷新后核对。")


def _hints(db, who, cache):
    import managed_evidence

    if who not in cache:
        cache[who] = managed_evidence.weights(db, who)
    return cache[who]


def _match(db, rule, row, cache):
    import automation_policy as policy
    import managed_learning

    who = (rule["project"], rule["owner"])
    if (rule["target"] not in destinations(db, who) or row["occurred"] < rule["since"]
            or row["action"] == "historical" or row["source"] != "learning"):
        return None
    # An ordinary writer can store an authorized note, but cannot exercise
    # the personal learning permission by borrowing a paired client label.
    if not db.execute("""SELECT 1 FROM learn_events WHERE id=? AND project=? AND owner=?
            AND client=? AND note=? AND revision=? AND origin='user'
            AND status IN ('added','updated') AND op IN ('remember','confirm','correct','extend')""",
            (row["source_event"], *who, row["client"], row["note"], row["revision"])).fetchone():
        return None
    candidate = managed_learning.filing_candidate(
        db, who, row["note"], row["revision"], hints=_hints(db, who, cache)
    )
    if (not candidate or candidate["event"] != row["id"] or candidate["topic"] != normalize(rule["topic"])):
        return None
    return policy.paired(db, who, row["client"])


_READY = """SELECT r.* FROM filing_rules r
    JOIN automation_modes a ON a.project=r.project AND a.owner=r.owner
    WHERE a.mode IN ('local','managed') AND NOT EXISTS (
        SELECT 1 FROM automation_holds h WHERE h.owner=r.owner AND h.project IN (r.project,r.target)
        AND h.suspended=1) AND EXISTS (
        SELECT 1 FROM memory_events e WHERE e.project=r.project AND e.owner=r.owner
         AND e.seq>r.cursor AND e.action<>'historical' AND e.source='learning')
    ORDER BY r.cursor,r.id LIMIT 1"""


def tick(store):
    """At most eight new events per transaction. No backfill or network."""
    from file_guard import local_scan

    with store.db() as db:
        if not db.execute(_READY).fetchone():
            return False
    with store.db(True) as db, local_scan():
        rule = db.execute(_READY).fetchone()
        if not rule:
            return False
        rows = db.execute("""SELECT * FROM memory_events WHERE project=? AND owner=? AND seq>?
            AND action<>'historical' AND source='learning' ORDER BY seq LIMIT 8""",
            (rule["project"], rule["owner"], rule["cursor"])).fetchall()
        cache = {}
        for row in rows:
            binding = _match(db, rule, row, cache)
            if binding:
                db.execute("INSERT OR IGNORE INTO filing_links VALUES(?,?,?,?,?)",
                           (rule["id"], row["id"], row["note"], row["revision"], binding))
        db.execute("UPDATE filing_rules SET cursor=? WHERE id=?", (rows[-1]["seq"], rule["id"]))
        return True


def recent(db, who, limit=12):
    """Hide a revoked or invalid target altogether; never return its stale excerpt."""
    import automation_policy as policy
    import managed_learning

    if policy.mode(db, who) == "paused":
        return []
    items, cache = {}, {}
    for r in db.execute("""
        SELECT r.*,e.seq,e.id AS event_id,l.binding,n.title,n.body FROM filing_rules r
          JOIN filing_links l ON l.rule=r.id
          JOIN memory_events e ON e.id=l.event AND e.note=l.note AND e.revision=l.revision
          JOIN notes n ON n.id=l.note AND n.revision=l.revision
        WHERE r.owner=? AND ? IN (r.project,r.target)
          AND e.project=r.project AND e.owner=r.owner AND n.project=r.project AND n.owner=r.owner
        ORDER BY e.seq DESC LIMIT ?""", (who[1], who[0], limit * 2)):
        event = db.execute("SELECT * FROM memory_events WHERE id=?", (r["event_id"],)).fetchone()
        if not r["binding"] or _match(db, r, event, cache) != r["binding"]:
            continue
        items[r["seq"]] = dict(note=event["note"], revision=event["revision"], topic=r["topic"],
                               source=r["project"], target=r["target"], state="filed", title=r["title"],
                               excerpt=r["body"][:240], reason="项目明确，已按本人授权归库，原文仍在来源空间。")
    if policy.mode(db, who) in ("managed", "local"):
        targets = destinations(db, who)
        rules = {normalize(row["topic"]): row for row in db.execute(
            "SELECT topic,target,since,cursor FROM filing_rules WHERE project=? AND owner=?", who)
            if row["target"] in targets}
        for r in db.execute("""
            SELECT e.*,n.title FROM memory_events e JOIN notes n ON n.id=e.note AND n.revision=e.revision
            WHERE e.project=? AND e.owner=? AND e.action<>'historical'
              AND e.source='learning' AND n.status='active' AND n.scope='private'
              AND n.project=e.project AND n.owner=e.owner ORDER BY e.seq DESC LIMIT ?""", (*who, limit)):
            if r["seq"] in items:
                continue
            hints = _hints(db, who, cache)
            cue = managed_learning.filing_candidate(db, who, r["note"], r["revision"], hints=hints)
            # An unqualified event is not permission to display any material.
            if not cue:
                status = managed_learning.filing_disposition(
                    db, who, r["note"], r["revision"], hints=hints
                )
                if not status:
                    continue
            else:
                rule = rules.get(cue["topic"])
                if not targets:
                    reason = "没有可用的本人私人目标空间。"
                elif not rule:
                    reason = "该项目尚无可用的归库规则。"
                elif r["occurred"] < rule["since"]:
                    reason = "这条记忆早于授权时间，旧记录不会自动补录。"
                elif r["seq"] > rule["cursor"]:
                    reason = "后台尚未处理到这条记忆，处理时会核对配对和学习回执。"
                else:
                    # The cursor also covers events from before authorization.
                    reason = "该版本不在新增范围内，或未通过归库时的来源核对。"
                status = dict(state="private", reason=reason)
            items[r["seq"]] = dict(note=r["note"], revision=r["revision"], topic=cue["topic"] if cue else "",
                                   source=who[0], target=who[0], title=r["title"], **status)
    return [items[k] for k in sorted(items, reverse=True)[:limit]]
