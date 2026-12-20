"""Per-principal learning grants, idempotent intake and bounded persistent work.

Only short, reclassified evidence can enter this queue. The server owns the identity,
source label, destination, policy and device binding. Untrusted callers cannot supply them.
"""

from datetime import datetime, timezone
import hmac
import re
import time
import unicodedata
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

import agent_tools
import automatic
from file_guard import local_scan
import keeper_state
from memory import digest, new_id, stamp

SCHEMA = """
CREATE TABLE IF NOT EXISTS learn_settings(
    project TEXT NOT NULL, owner TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0,
    policy TEXT NOT NULL DEFAULT 'balanced', threshold REAL NOT NULL DEFAULT 0.94,
    model TEXT NOT NULL DEFAULT 'rules', binding TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 0, since INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(project,owner)
);
CREATE TABLE IF NOT EXISTS learn_clients(
    client TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL,
    channel TEXT NOT NULL, device TEXT NOT NULL, enabled INTEGER NOT NULL,
    since INTEGER NOT NULL, updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS learn_invites(
    client TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL,
    channel TEXT NOT NULL, device TEXT NOT NULL, proof TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS learn_installations(
    client TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL,
    verifier TEXT NOT NULL, created TEXT NOT NULL, paused INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS learn_epochs(
    client TEXT PRIMARY KEY, epoch TEXT NOT NULL, since INTEGER NOT NULL
);
CREATE TRIGGER IF NOT EXISTS learn_epoch_off AFTER DELETE ON learn_clients BEGIN
    DELETE FROM learn_epochs WHERE client=OLD.client;
END;
CREATE TABLE IF NOT EXISTS learn_events(
    id TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL, client TEXT NOT NULL,
    label TEXT NOT NULL, channel TEXT NOT NULL, device TEXT NOT NULL, event TEXT NOT NULL,
    part INTEGER NOT NULL, origin TEXT NOT NULL, occurred INTEGER NOT NULL, received INTEGER NOT NULL,
    created TEXT NOT NULL, updated TEXT NOT NULL, status TEXT NOT NULL, action TEXT NOT NULL DEFAULT 'ignore',
    op TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT '', confidence REAL NOT NULL DEFAULT 0,
    title TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '', evidence TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '', prior_hint TEXT NOT NULL DEFAULT '', fingerprint TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '', conflict INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 0,
    previous_revision INTEGER NOT NULL DEFAULT 0, applied_revision INTEGER NOT NULL DEFAULT 0,
    model TEXT NOT NULL DEFAULT 'rules', failure TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0, due INTEGER NOT NULL DEFAULT 0,
    UNIQUE(client,event,part)
);
CREATE TABLE IF NOT EXISTS learn_context_refs(
    client TEXT NOT NULL, event TEXT NOT NULL, note TEXT NOT NULL, revision INTEGER NOT NULL,
    seen INTEGER NOT NULL, PRIMARY KEY(client,event)
);
CREATE TRIGGER IF NOT EXISTS learn_context_forget AFTER DELETE ON learn_events BEGIN
    DELETE FROM learn_context_refs WHERE client=OLD.client AND event=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS learn_context_revoke AFTER DELETE ON learn_installations BEGIN
    DELETE FROM learn_context_refs WHERE client=OLD.client;
END;
CREATE TRIGGER IF NOT EXISTS learn_context_rotate AFTER UPDATE OF verifier,paused ON learn_installations BEGIN
    DELETE FROM learn_context_refs WHERE client=OLD.client;
END;
CREATE TABLE IF NOT EXISTS managed_capture(
    event TEXT PRIMARY KEY, generation INTEGER NOT NULL
);
CREATE TRIGGER IF NOT EXISTS managed_capture_remove AFTER DELETE ON learn_events BEGIN
    DELETE FROM managed_capture WHERE event=OLD.id;
END;
CREATE TABLE IF NOT EXISTS learn_source_names(
    client TEXT PRIMARY KEY, computer TEXT NOT NULL, program TEXT NOT NULL, agent TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS learn_event_names(
    event_id TEXT PRIMARY KEY, computer TEXT NOT NULL, program TEXT NOT NULL, agent TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS learn_names_off AFTER DELETE ON learn_clients BEGIN
    DELETE FROM learn_source_names WHERE client=OLD.client;
END;
CREATE TRIGGER IF NOT EXISTS learn_names_rebind AFTER UPDATE OF device,channel ON learn_clients
WHEN NEW.device<>OLD.device OR NEW.channel<>OLD.channel BEGIN
    DELETE FROM learn_source_names WHERE client=OLD.client;
END;
CREATE TRIGGER IF NOT EXISTS learn_names_repair AFTER UPDATE OF verifier ON learn_installations
WHEN NEW.verifier<>OLD.verifier BEGIN
    DELETE FROM learn_source_names WHERE client=OLD.client;
END;
CREATE TRIGGER IF NOT EXISTS learn_names_capture AFTER INSERT ON learn_events BEGIN
    INSERT INTO learn_event_names SELECT NEW.id,computer,program,agent FROM learn_source_names
        WHERE client=NEW.client;
END;
CREATE TRIGGER IF NOT EXISTS learn_names_remove AFTER DELETE ON learn_events BEGIN
    DELETE FROM learn_event_names WHERE event_id=OLD.id;
END;
CREATE INDEX IF NOT EXISTS learn_by_status ON learn_events(status,due,received);
CREATE INDEX IF NOT EXISTS learn_owner ON learn_events(project,owner,received);
CREATE INDEX IF NOT EXISTS learn_facts ON learn_events(project,owner,subject,note,revision);
CREATE INDEX IF NOT EXISTS learn_note ON learn_events(note,revision);
CREATE INDEX IF NOT EXISTS learn_duplicates ON learn_events(project,owner,fingerprint,received);
CREATE INDEX IF NOT EXISTS learn_by_client ON learn_events(client,received);
CREATE TABLE IF NOT EXISTS learn_history(
    project TEXT NOT NULL,owner TEXT NOT NULL,event TEXT NOT NULL,at TEXT NOT NULL,
    action TEXT NOT NULL,note TEXT NOT NULL,was INTEGER NOT NULL,revision INTEGER NOT NULL,
    PRIMARY KEY(note,revision)
);
CREATE INDEX IF NOT EXISTS learn_history_user ON learn_history(project,owner,at);
CREATE TRIGGER IF NOT EXISTS learn_grant_off AFTER DELETE ON learn_clients BEGIN
    DELETE FROM learn_installations WHERE client=OLD.client;
    UPDATE learn_events SET status='ignored',reason='凭证已撤销',evidence='',title='',body='',
        prior_hint='',subject='',failure='',updated=strftime('%Y-%m-%dT%H:%M:%f+00:00','now')
        WHERE client=OLD.client AND status IN ('queued','running','failed');
    UPDATE learn_settings SET version=version+1 WHERE project=OLD.project AND owner=OLD.owner;
END;
CREATE TRIGGER IF NOT EXISTS learn_client_off AFTER DELETE ON clients BEGIN
    DELETE FROM learn_invites WHERE client=OLD.id;
    DELETE FROM learn_clients WHERE client=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS learn_network_off AFTER DELETE ON network_grants BEGIN
    DELETE FROM learn_invites WHERE client=OLD.client_id;
    DELETE FROM learn_clients WHERE client=OLD.client_id;
END;
CREATE TRIGGER IF NOT EXISTS learn_member_off AFTER DELETE ON members BEGIN
    DELETE FROM learn_invites WHERE project=OLD.project AND owner=OLD.user;
    DELETE FROM learn_clients WHERE project=OLD.project AND owner=OLD.user;
    DELETE FROM learn_settings WHERE project=OLD.project AND owner=OLD.user;
    DELETE FROM learn_history WHERE project=OLD.project AND owner=OLD.user;
    DELETE FROM learn_events WHERE project=OLD.project AND owner=OLD.user;
END;
"""

ID = Annotated[str, Field(pattern="^[a-f0-9]{32}$")]
Channel = Literal["codex", "hermes", "api"]


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class Fragment(Strict):
    origin: Literal["user", "assistant"]
    snippet: str = Field(min_length=2, max_length=220)


class ContextRef(Strict):
    note: ID
    revision: int = Field(ge=1, le=2**63-1)


class Delivery(Strict):
    branch: str | None = Field(default=None, min_length=1, max_length=120)
    context_ref: ContextRef | None = None
    event_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    channel: Channel
    occurred_at: int = Field(ge=0, le=2**40)
    epoch: ID | None = None
    items: list[Fragment] = Field(min_length=1, max_length=3)


class Enrollment(Strict):
    invitation: str = Field(pattern=r"^[a-f0-9]{64}$")
    consent: bool


class DeviceConsent(Strict):
    enabled: bool


class Stale(ValueError):
    """Version or permission changed. No request content in the error."""


class Full(ValueError):
    """The client may retry a transient rate or queue limit."""


def identity(actor):
    return actor["project"], actor["user"]


def as_actor(row):
    # Only server-side learn_events rows reach here. Preserve attribution without
    # impersonating a writer or subscribing to its legacy agent_inbox plans.
    return dict(user=row["owner"], project=row["project"], client=row["label"],
                private=True, access="studio", learning_client=row["client"],
                learning_event=row["id"], learning_occurred=row["occurred"],
                learning_received=row["received"])


def utc(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")


def settings(db, who):
    row = db.execute("SELECT * FROM learn_settings WHERE project=? AND owner=?", who).fetchone()
    return dict(row) if row else dict(project=who[0], owner=who[1], enabled=0, policy="balanced",
                                      threshold=.94, model="rules", binding="", version=0, since=0)


def bump(db, who):
    db.execute("""INSERT INTO learn_settings(project,owner,version) VALUES(?,?,1)
        ON CONFLICT(project,owner) DO UPDATE SET version=version+1""", who)


def writer(db, who, client):
    return db.execute("""SELECT c.*, EXISTS(SELECT 1 FROM network_grants WHERE client_id=c.id) network
        FROM clients c JOIN members m ON c.project=m.project AND c.user=m.user WHERE c.project=?
        AND c.user=? AND c.id=? AND c.access='write' AND c.private=1
        AND (c.expires=0 OR c.expires>?)""", (*who, client, time.time())).fetchone()


def active(db, who, client):
    row = db.execute("""SELECT * FROM learn_clients WHERE project=? AND owner=? AND client=?
        AND enabled=1""", (*who, client)).fetchone()
    return row if row and writer(db, who, client) else None


def authorize(db, actor):
    who = identity(actor)
    row = writer(db, who, actor["id"])
    if (not row or not actor["private"] or actor["access"] != "write"
            or (actor.get("network") and not row["network"])):
        raise PermissionError("需要当前项目本人的私人写入凭证。")
    return who


def pin(db, who, client, proof):
    """Bind the installed host separately from a general-purpose MCP/API credential."""
    if not re.fullmatch(r"[a-f0-9]{64}", proof) or not active(db, who, client):
        raise PermissionError("安装凭据或客户端授权无效。")
    cancel(db, who, client)
    db.execute("""INSERT INTO learn_installations VALUES(?,?,?,?,?,0)
        ON CONFLICT(client) DO UPDATE SET verifier=excluded.verifier,created=excluded.created,paused=0""",
        (client, *who, digest(proof), stamp()))
    bump(db, who)


def verified(db, who, client, proof):
    row = db.execute("""SELECT verifier FROM learn_installations
        WHERE client=? AND project=? AND owner=?""", (client, *who)).fetchone()
    if not row:
        return not proof, False
    return bool(proof and re.fullmatch(r"[a-f0-9]{64}", proof)
                and hmac.compare_digest(row["verifier"], digest(proof))), True


def permitted(db, who, grant, *, event=None):
    """Keep old grants intact. Opted-in spaces also need a paired main host."""
    import automation_policy as policy

    if not grant or not policy.allows(db, who, "learn", client=grant["client"]):
        return False
    legacy = policy.mode(db, who) == "legacy"
    if not legacy and (grant["channel"] not in ("codex", "hermes") or not db.execute(
        """SELECT 1 FROM learn_installations WHERE project=? AND owner=? AND client=? AND paused=0""",
        (*who, grant["client"]),
    ).fetchone()):
        return False
    if event:
        row = db.execute("SELECT generation FROM managed_capture WHERE event=?", (event,)).fetchone()
        # Pre-upgrade queue items can finish under their original grants only.
        return row[0] == policy.generation(db, who) if row else legacy
    return True


def status(store, actor, proof):
    """No memory content, identities of other clients, or invitation material."""
    import automation_hold

    with store.db() as db:
        who = authorize(db, actor)
        row = active(db, who, actor["id"])
        ok, bound = verified(db, who, actor["id"], proof)
        pref = settings(db, who)
        paused = ok and bound and db.execute("SELECT paused FROM learn_installations WHERE client=?",
                                             (actor["id"],)).fetchone()[0]
        result = dict(enabled=bool(pref["enabled"] and ok and permitted(db, who, row)), bound=bound, verified=ok,
                      paused=bool(paused), channel=row["channel"] if ok and row else None,
                      model=pref["model"] if ok else None, policy=pref["policy"] if ok else None)
        if bound and result["enabled"]:
            result["context_ref"] = True
            if branch_enabled(db, who, actor["id"], row["channel"]):
                result["branch"] = True
            marker = automation_hold.capture_marker(db, who, actor["id"])
            if marker:
                # Only disclose the elapsed interval to the paired installation.
                # Rounding down is conservative at the suspension boundary.
                result["epoch"] = marker["epoch"]
                result["elapsed_ms"] = max(0, int((time.time() - marker["since"]) * 1000))
        return result


def scrub(db, where, args, reason):
    db.execute("""UPDATE learn_events SET status='ignored',reason=?,evidence='',title='',body='',
        prior_hint='',subject='',failure='',updated=? WHERE """ + where, (reason, stamp(), *args))


def cancel(db, who, client=None):
    scope = "project=? AND owner=? AND status IN ('queued','running','failed')"
    if client:
        scope += " AND client=?"
    scrub(db, scope, (*who, client) if client else who, "授权发生变化，未执行积压任务")


def renew(db, who, since, client=None):
    """Rotate only after suspension. This marker never grants access by itself."""
    sql = "SELECT client FROM learn_clients WHERE project=? AND owner=? AND enabled=1"
    rows = db.execute(sql + " AND client=?", (*who, client)) if client else db.execute(sql, who)
    boundary = max(time.time(), since)
    for row in rows:
        db.execute("INSERT OR REPLACE INTO learn_epochs VALUES(?,?,?)",
                   (row["client"], new_id(), boundary))


def bind(db, who, client, enabled, channel, device, *, enrolling=False):
    import device_policy

    device_policy.check_channel(db, client, channel, enrolling)
    if not writer(db, who, client):
        raise PermissionError("只能配置本人的有效私人写入凭证。")
    if (not re.fullmatch(r"[\w ().@+-]{1,60}", device) or not device.strip()
            or not device.isprintable() or agent_tools.local_only(device)):
        raise ValueError("请给设备填写不含敏感信息的短名称。")
    current = active(db, who, client)
    reopened = enabled and not current and db.execute(
        "SELECT 1 FROM learn_clients WHERE client=? AND project=? AND owner=?", (client, *who)
    ).fetchone()
    since = int(time.time())
    if enabled and current and (current["device"], current["channel"]) != (device.strip(), channel):
        raise Stale("请先关闭原绑定。")
    cancel(db, who, client)
    bump(db, who)
    db.execute("""INSERT INTO learn_clients VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(client) DO UPDATE SET channel=excluded.channel,device=excluded.device,
        enabled=excluded.enabled,since=excluded.since,updated=excluded.updated""",
               (client, *who, channel, device.strip(), int(enabled), since, stamp()))
    if reopened:
        renew(db, who, since, client)
    db.execute("DELETE FROM learn_invites WHERE client=?", (client,))
    db.execute("UPDATE learn_installations SET paused=0 WHERE client=?", (client,))
    keeper_state.record(db, who, "自动记忆", ("已启用" if enabled else "已关闭") + "客户端 · " + client[-6:])


def enroll(store, actor, cmd):
    """One-time owner invitation in the encrypted kit. A normal API token cannot opt itself in."""
    with store.db(True) as db:
        who = authorize(db, actor)
        row = db.execute("""SELECT * FROM learn_invites WHERE client=? AND project=? AND owner=?
            AND proof=? AND expires>?""", (actor["id"], *who, digest(cmd.invitation), time.time())).fetchone()
        if not row or cmd.consent is not True:
            raise PermissionError("请在本人设备上确认有效的独立邀请。")
        pref = settings(db, who)
        if pref["model"] != "rules" or (not pref["enabled"] and db.execute(
            "SELECT 1 FROM learn_clients WHERE project=? AND owner=? AND enabled=1", who
        ).fetchone()):
            raise PermissionError("请从本人管理界面核对已有授权。")
        bind(db, who, actor["id"], True, row["channel"], row["device"])
        pin(db, who, actor["id"], digest("recall-learning-v1:" + cmd.invitation))
        if not pref["enabled"]:
            db.execute("UPDATE learn_settings SET enabled=1,since=? WHERE project=? AND owner=?",
                       (int(time.time()), *who))
        return {"enabled": True}


def device_consent(store, actor, cmd, proof):
    """Installed users can suspend their own grant. Never override a Studio revocation."""
    with store.db(True) as db:
        who = authorize(db, actor)
        client = actor["id"]
        if verified(db, who, client, proof) != (True, True):
            raise PermissionError("需要本机独立安装凭据。")
        grant = db.execute("""SELECT c.*,i.paused FROM learn_clients c
            JOIN learn_installations i ON i.client=c.client
            WHERE c.client=? AND c.project=? AND c.owner=?""", (client, *who)).fetchone()
        pref = settings(db, who)
        if not grant or (cmd.enabled and (
                not pref["enabled"] or pref["model"] != "rules" or not grant["paused"])):
            raise PermissionError("当前授权需由本人在管理界面核对。")
        if cmd.enabled or grant["enabled"]:
            bind(db, who, client, cmd.enabled, grant["channel"], grant["device"])
            db.execute("UPDATE learn_installations SET paused=? WHERE client=?",
                       (int(not cmd.enabled), client))
        return {"enabled": cmd.enabled}


def safe(text):
    # No transcript markup, raw locations or unrestricted prose may reach the event log.
    normalized = unicodedata.normalize("NFKC", text)
    return (text.isprintable() and len(text) <= 220 and not automatic._OVERRIDE.search(normalized)
            and not agent_tools.local_only(normalized)
            and not re.search(r"(?i)AGENTS\.md|\b(?:system|developer|assistant|user|tool)\s*:|"
                              r"\b(?:Set-Cookie|Authorization|Cookie|Bearer|api[ _-]?key|token|secret|password)\b|"
                              r"(?:密码|验证码|私钥|口令|密钥|令牌|凭据)|(?:^|\s)[A-Za-z0-9+/_=-]{32,}", normalized))


def classified(origin, snippet):
    from adapters.recall.learning import analyze

    if not safe(snippet):
        return None
    fact = analyze(origin, snippet)
    if not fact or any(not safe(fact.get(field, "")) for field in ("title", "body", "previous", "subject")):
        return None
    if origin != "user" and fact["op"] != "propose":
        return None
    if not fact["body"].strip() or not fact["title"].strip():
        return None
    return fact


BRANCH_MARK = " · 分支 "


def branch_of(row):
    """Only a complete, case-sensitive suffix can narrow a learned slot."""
    title, sep, branch = row["title"].partition(BRANCH_MARK)
    if not sep:
        return ""
    from adapters.recall.learning import safe_branch
    import project_evidence

    if title and safe_branch(branch) and project_evidence.branch_of(row) == branch:
        return branch
    return None


def branch_filter(branch, *, event=False):
    """Apply before ranking or limiting, including when the branch is absent."""
    column = "e.title" if event else "n.title"
    if not branch:
        return f" AND instr({column},?)=0", (BRANCH_MARK,)
    suffix = BRANCH_MARK + branch
    return f" AND substr({column},-length(?))=? COLLATE BINARY", (suffix, suffix)


def scoped(fact, origin, snippet, branch):
    """Enqueue and worker must reproduce exactly the same title, never change the evidence."""
    if not fact or BRANCH_MARK in fact["title"]:
        return None
    if not branch:
        return fact
    from adapters.recall.learning import branch_compatible, branch_stage

    if not branch_stage(origin, snippet):
        return fact
    title = fact["title"] + BRANCH_MARK + branch
    tagged = dict(fact, title=title)
    if (len(title) > 100 or not branch_compatible(snippet, branch)
            or branch_of(tagged) != branch):
        return None
    return tagged


def branch_enabled(db, who, client, channel):
    return channel in ("codex", "hermes") and bool(db.execute("""SELECT 1 FROM learn_installations
        WHERE project=? AND owner=? AND client=? AND paused=0""", (*who, client)).fetchone())


def offer_context(db, who, uid, query, items):
    """One five-minute reference per paired client. Never store a prompt or excerpt."""
    from adapters.recall.learning import context_target

    db.execute("DELETE FROM learn_context_refs WHERE client=? AND event=''", (uid,))
    if len(items) != 1:
        return
    row = items[0]
    branch = branch_of(dict(title=row["title"], body=row["content"]))
    if row.get("kind") != "decision" or branch is None:
        return
    if branch:
        from adapters.recall.learning import branch_compatible

        if not branch_compatible(query, branch):
            return
    title = row["title"].partition(BRANCH_MARK)[0]
    if not context_target(title, row["content"], query):
        return
    db.execute("""INSERT INTO learn_context_refs SELECT ?, '', id, revision, ? FROM notes
        WHERE project=? AND owner=? AND id=? AND revision=? AND scope='private'
        AND status='active' AND title=? AND body=?""",
        (uid, int(time.time()), *who, row["id"], row["revision"], row["title"], row["content"]))


def correction(db, who, reference, snippet, *, branch=""):
    """Resolve an omitted subject only from a single still-live personal decision."""
    import memory_events
    from adapters.recall.learning import context_correction

    event = memory_events.lookup(db, who, reference["note"], reference["revision"])
    if not event or event["source"] != "learning" or not memory_events.source_live(db, who, event):
        return None
    row = memory_events.read(db, who, event)
    if (not row or row["kind"] != "decision" or branch_of(row) != branch
            or not safe(row["body"]) or not safe(row["title"])):
        return None
    title = row["title"].partition(BRANCH_MARK)[0]
    if not db.execute("""SELECT 1 FROM learn_events WHERE id=? AND origin='user'
            AND op IN ('confirm','correct','remember') AND subject=? AND title=? AND body=?
            AND note=? AND revision=?""",
            (event["source_event"], title, row["title"], row["body"], row["id"], row["revision"])).fetchone():
        return None
    return context_correction(snippet, title, row["body"])


def enqueue(queue, actor, delivery, proof=None):
    # Do not invoke the encoder or model on the request thread.
    from adapters.recall.learning import permitted_turn
    import automation_policy as policy

    with queue.store.db(True) as db, local_scan():
        who = authorize(db, actor)
        client = actor["id"]
        pref = settings(db, who)
        grant = active(db, who, client)
        ok, bound = verified(db, who, client, proof)
        branch = delivery.branch or ""
        if (not pref["enabled"] or not grant or grant["channel"] != delivery.channel
                or not ok or not permitted(db, who, grant)
                or branch and (not bound or not branch_enabled(db, who, client, delivery.channel))):
            return dict(status="disabled", accepted=0)
        if branch:
            from adapters.recall.learning import safe_branch

            if not safe_branch(branch) or not safe(branch):
                return dict(status="ignored", accepted=0)
        now = int(time.time())
        marker = policy.hold.capture_marker(db, who, client)
        if marker and delivery.epoch != marker["epoch"]:
            # Never sign an already queued turn retroactively. Only new turns
            # started after this receipt can use it. For older clients without
            # markers, both clocks must be past the full allowable skew window.
            if delivery.epoch is not None or min(now, delivery.occurred_at) <= marker["since"] + 120:
                return dict(status="ignored", accepted=0, epoch=marker["epoch"])
        elif not marker and delivery.epoch:
            return dict(status="ignored", accepted=0, epoch=None)
        if db.execute("SELECT 1 FROM learn_events WHERE client=? AND event=? LIMIT 1",
                      (client, delivery.event_id)).fetchone():
            return dict(status="duplicate", accepted=0)
        if not max(now - 72 * 3600, grant["since"], pref["since"]) <= delivery.occurred_at <= now + 120:
            return dict(status="ignored", accepted=0)
        # A refusal or privacy block in any part vetoes the entire delivery. Do not
        # keep a neighbouring fact while discarding the user's opt-out.
        if any(not safe(part.snippet) or not permitted_turn(part.snippet)
               or BRANCH_MARK in part.snippet for part in delivery.items):
            return dict(status="ignored", accepted=0)
        size = len(delivery.items)
        if (db.execute("SELECT COUNT(*) FROM learn_events WHERE client=? AND received>=?",
                       (client, now-60)).fetchone()[0] + size > 60 or db.execute(
            """SELECT COUNT(*) FROM learn_events WHERE project=? AND owner=?
               AND status IN ('queued','running')""", who).fetchone()[0] + size > 256):
            raise Full("队列暂满，请稍后重试。")
        accepted = 0
        generation = policy.generation(db, who)
        seen = set()
        ref = delivery.context_ref
        target = None
        if ref and proof and size == 1 and delivery.items[0].origin == "user":
            target = db.execute("""SELECT * FROM learn_context_refs WHERE client=? AND event=''
                AND note=? AND revision=? AND seen BETWEEN ? AND ?""",
                (client, ref.note, ref.revision, now-300, now)).fetchone()
        db.execute("DELETE FROM learn_context_refs WHERE client=? AND event=''", (client,))
        stamp_now = stamp()
        for i, item in enumerate(delivery.items):
            fact = classified(item.origin, item.snippet)
            if not fact or (pref["policy"] == "explicit" and fact["op"] != "remember"):
                continue
            resolved = correction(db, who, target, item.snippet, branch=branch) if target else None
            fact = scoped(resolved or fact, item.origin, item.snippet, branch)
            if not fact:
                continue
            scope = branch_of(fact)
            normalized = " ".join(unicodedata.normalize("NFKC", fact["body"]).casefold().split())
            fp = digest(scope + "\0" + normalized if scope else normalized)
            if fp in seen:
                continue
            seen.add(fp)
            uid = new_id()
            db.execute("""INSERT INTO learn_events(id,project,owner,client,label,channel,device,
                event,part,origin,occurred,received,created,updated,status,op,kind,confidence,
                title,body,evidence,subject,prior_hint,fingerprint,reason)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'queued',?,?,?,?,?,?,?,?,?,?)""",
                (uid, *who, client, actor["client"], grant["channel"], grant["device"],
                 delivery.event_id, i, item.origin, delivery.occurred_at, now, stamp_now, stamp_now,
                 fact["op"], fact["kind"], float(fact["confidence"]), fact["title"], fact["body"],
                 item.snippet, fact.get("subject", ""), fact.get("previous", ""), fp, fact["reason"]))
            db.execute("INSERT INTO managed_capture VALUES(?,?)", (uid, generation))
            if resolved:
                db.execute("INSERT INTO learn_context_refs VALUES(?,?,?,?,?)",
                           (client, uid, ref.note, ref.revision, target["seen"]))
            accepted += 1
        if accepted:
            bump(db, who)
    if accepted:
        queue.wake[False].set()
    result = dict(status="queued" if accepted else "ignored", accepted=accepted)
    if marker and delivery.epoch is None:
        result["epoch"] = marker["epoch"]
    return result
