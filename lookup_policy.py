"""Narrow, revocable consent for signed interactive questions, separate from scheduled analysis."""

import datetime
import json
import time

import automation_policy as policy
from memory import digest, new_id, stamp
from ranking import normalize

SCHEMA = """
CREATE TABLE IF NOT EXISTS automation_lookup_grants(
    client TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL,
    binding TEXT NOT NULL, nonce TEXT NOT NULL, granted TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS lookup_mode AFTER UPDATE OF providers,sources ON automation_modes
WHEN NEW.providers<>OLD.providers OR NEW.sources<>OLD.sources BEGIN
    DELETE FROM automation_lookup_grants WHERE project=OLD.project AND owner=OLD.owner AND (
        NEW.providers<>OLD.providers OR NOT EXISTS(
         SELECT 1 FROM json_each(NEW.sources) s JOIN json_each(OLD.sources) p ON s.key=p.key AND s.value=p.value
          WHERE s.key=automation_lookup_grants.client));
END;
CREATE TRIGGER IF NOT EXISTS lookup_clear AFTER DELETE ON automation_modes BEGIN
    DELETE FROM automation_lookup_grants WHERE project=OLD.project AND owner=OLD.owner;
END;
CREATE TRIGGER IF NOT EXISTS lookup_network_off AFTER DELETE ON network_grants BEGIN
    DELETE FROM automation_lookup_grants WHERE client=OLD.client_id;
END;
CREATE TRIGGER IF NOT EXISTS lookup_unpair AFTER DELETE ON learn_installations BEGIN
    DELETE FROM automation_lookup_grants WHERE client=OLD.client;
END;
CREATE TRIGGER IF NOT EXISTS lookup_rotate AFTER UPDATE OF paused,verifier ON learn_installations BEGIN
    DELETE FROM automation_lookup_grants WHERE client=OLD.client;
END;
CREATE TRIGGER IF NOT EXISTS lookup_source AFTER UPDATE OF channel,enabled,device ON learn_clients BEGIN
    DELETE FROM automation_lookup_grants WHERE client=OLD.client;
END;
CREATE TRIGGER IF NOT EXISTS lookup_stop AFTER UPDATE OF enabled ON learn_settings
WHEN NEW.enabled=0 BEGIN
    DELETE FROM automation_lookup_grants WHERE project=NEW.project AND owner=NEW.owner;
END;
"""


def _eligible(db, queue, who, uid):
    if policy.mode(db, who) != "managed":
        return ""
    pair = policy.paired(db, who, uid)
    if not pair:
        return ""
    providers = queue.providers_for(who)
    allowed = json.loads(policy.record(db, who)["providers"])
    # The user approves the current two providers as a set. No implicit failover.
    names = ("flash", "astra")
    if any(name not in providers or not policy.allows(db, who, "global_cloud", client=uid, provider=name)
           for name in names):
        return ""
    bound = policy.bindings(queue, who, names)
    if any(allowed.get(name) != bound.get(name) or not bound.get(name) for name in names):
        return ""
    return digest(json.dumps([pair, bound], sort_keys=True))


def scope(db, queue, who):
    eligible = {}
    for uid, in db.execute("SELECT client FROM learn_clients WHERE project=? AND owner=? AND enabled=1", who):
        binding = _eligible(db, queue, who, uid)
        if binding:
            eligible[uid] = binding
    saved = {r[0]: (r[1], r[2]) for r in db.execute(
        "SELECT client,binding,nonce FROM automation_lookup_grants WHERE project=? AND owner=?", who)}
    effective = [uid for uid, b in eligible.items() if saved.get(uid, ("",))[0] == b]
    public = dict(eligible=sorted(eligible), active=sorted(effective), granted=len(saved))
    return public, digest(json.dumps([eligible, saved], sort_keys=True))


def configure(db, queue, who, enabled):
    """Called only by the authenticated owner settings handler after checking its snapshot."""
    public, _ = scope(db, queue, who)
    if enabled and not public["eligible"]:
        raise ValueError("可用连接已变化，请重新核对。")
    db.execute("DELETE FROM automation_lookup_grants WHERE project=? AND owner=?", who)
    if enabled:
        for uid in public["eligible"]:
            db.execute("INSERT INTO automation_lookup_grants VALUES(?,?,?,?,?,?)",
                       (uid, *who, _eligible(db, queue, who, uid), new_id(), stamp()))


def permit(db, queue, actor, call, query, branch, sent):
    """The authenticated session, paired source, installed keys and policy must all still agree."""
    if not actor.get("private") or actor.get("access") != "write" or not actor.get("id"):
        return None
    who = actor["project"], actor["user"]
    uid = actor["id"]
    row = db.execute("""SELECT g.binding,g.nonce,g.granted,t.generation,t.received,t.channel
        FROM automation_lookup_grants g JOIN automation_turns t
        ON t.project=g.project AND t.owner=g.owner AND t.client=g.client
        WHERE t.call=? AND t.project=? AND t.owner=? AND t.client=?""", (call, *who, uid)).fetchone()
    if (not row or abs(int(time.time()) - row["received"]) > 15
            or policy.generation(db, who) != row["generation"]
            or not row["binding"] or _eligible(db, queue, who, uid) != row["binding"]):
        return None
    if actor.get("network") and not db.execute(
            "SELECT 1 FROM network_grants WHERE client_id=?", (uid,)).fetchone():
        return None
    # A specific project routing exception cannot be defeated by automatic escalation.
    subject = normalize(query)
    if any(topic and normalize(topic) in subject for topic, in db.execute(
            "SELECT topic FROM project_briefs WHERE project=? AND owner=?", who)):
        return None
    hold = policy.hold.state(db, who)
    # A pre-consent request must not acquire rights by being delayed or replayed.
    if (sent < datetime.datetime.fromisoformat(row["granted"]).timestamp()
            or hold and sent < hold["resumed"] or abs(time.time() - sent) > 15):
        return None
    return row["nonce"], row["generation"], hold["version"] if hold else 0, row["channel"]
