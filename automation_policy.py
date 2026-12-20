"""A space's background policy. Reading never grants, changes, or infers consent."""

import json
import time
import automation_hold as hold
import filing

SCHEMA = """
CREATE TABLE IF NOT EXISTS automation_modes(
    project TEXT NOT NULL, owner TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('paused','local','managed')),
    generation INTEGER NOT NULL,
    providers TEXT NOT NULL, sources TEXT NOT NULL, updated TEXT NOT NULL,
    PRIMARY KEY(project,owner)
);
CREATE TABLE IF NOT EXISTS automation_history(
    project TEXT NOT NULL, owner TEXT NOT NULL, generation INTEGER NOT NULL,
    previous TEXT NOT NULL, mode TEXT NOT NULL, providers TEXT NOT NULL,
    source_count INTEGER NOT NULL, changed TEXT NOT NULL,
    PRIMARY KEY(project,owner,generation)
);
CREATE TABLE IF NOT EXISTS automation_activity(
    client TEXT PRIMARY KEY, minute INTEGER NOT NULL, counts TEXT NOT NULL, received INTEGER NOT NULL
);
CREATE TRIGGER IF NOT EXISTS automation_forget AFTER DELETE ON members BEGIN
    DELETE FROM automation_modes WHERE project=OLD.project AND owner=OLD.user;
    DELETE FROM automation_history WHERE project=OLD.project AND owner=OLD.user;
    DELETE FROM automation_activity WHERE client IN
      (SELECT id FROM clients WHERE project=OLD.project AND user=OLD.user);
END;
CREATE TRIGGER IF NOT EXISTS automation_client_off AFTER DELETE ON clients BEGIN
    DELETE FROM automation_activity WHERE client=OLD.id;
END;
""" + hold.SCHEMA + filing.SCHEMA

# These tables belong to the optional learning service, not a standalone Store.
LEARNING_SCHEMA = """
CREATE TRIGGER IF NOT EXISTS automation_unpair AFTER DELETE ON learn_installations BEGIN
    DELETE FROM automation_activity WHERE client=OLD.client;
END;
CREATE TRIGGER IF NOT EXISTS automation_repair AFTER UPDATE OF verifier,paused ON learn_installations BEGIN
    DELETE FROM automation_activity WHERE client=OLD.client;
END;
CREATE TRIGGER IF NOT EXISTS automation_source_off AFTER UPDATE OF enabled,device,channel ON learn_clients BEGIN
    DELETE FROM automation_activity WHERE client=OLD.client;
END;
CREATE TRIGGER IF NOT EXISTS automation_capture_off AFTER UPDATE OF enabled ON learn_settings
WHEN NEW.enabled=0 BEGIN
    DELETE FROM automation_activity WHERE client IN (SELECT client FROM learn_clients
        WHERE project=NEW.project AND owner=NEW.owner);
END;
"""


def record(db, who):
    return db.execute("SELECT * FROM automation_modes WHERE project=? AND owner=?", who).fetchone()


def mode(db, who):
    if hold.suspended(db, who) and not hold.inspecting(db, who):
        return "paused"
    return saved_mode(db, who)


def saved_mode(db, who):
    row = record(db, who)
    return row["mode"] if row else "legacy"


def generation(db, who):
    row = record(db, who)
    return row["generation"] if row else 0


def targets(db):
    return [
        tuple(r)
        for r in db.execute("""SELECT a.project,a.owner FROM automation_modes a
        JOIN members m ON m.project=a.project AND m.user=a.owner
        WHERE a.mode IN ('local','managed') AND NOT EXISTS (
            SELECT 1 FROM automation_holds h WHERE h.project=a.project AND h.owner=a.owner AND h.suspended=1)
        ORDER BY a.project,a.owner""")
    ]


def paired(db, who, uid):
    """Opaque binding changes on re-pair or regrant. Client labels confer no rights."""
    return _pair_binding(db, who, uid, dormant=False)


def _pair_binding(db, who, uid, *, dormant):
    """A dormant fingerprint is for enrollment only, never an effective grant."""
    from memory import digest

    row = db.execute(
        """SELECT g.channel,g.updated,i.verifier,i.created,e.epoch
        FROM clients c JOIN learn_clients g ON c.id=g.client AND g.project=c.project AND g.owner=c.user
        JOIN learn_settings s ON s.project=g.project AND s.owner=g.owner
        JOIN learn_installations i ON i.client=g.client AND i.project=g.project AND i.owner=g.owner
        LEFT JOIN learn_epochs e ON e.client=g.client
        WHERE c.project=? AND c.user=? AND c.id=? AND c.private=1 AND c.access='write'
          AND (c.expires=0 OR c.expires>?) AND g.enabled=1 AND (s.enabled=1 OR ?)
          AND g.channel IN ('codex','hermes') AND i.paused=0""",
        (*who, uid, time.time(), dormant),
    ).fetchone()
    return digest(json.dumps([uid, *row])) if row else ""


def allows(db, who, operation, *, client=None, provider=None, topic=None):
    """Necessary scope check. Each calling subsystem must also check its own grant."""
    if not db.execute("SELECT 1 FROM members WHERE project=? AND user=?", who).fetchone():
        return False
    if hold.suspended(db, who) and not hold.inspecting(db, who):
        return False
    policy = record(db, who)
    current = policy["mode"] if policy else "legacy"
    if current == "paused":
        return False
    if operation == "maintain":
        return current in ("legacy", "local", "managed")
    if operation == "learn":
        if not client:
            return False
        if current == "legacy":
            import learn_store

            return bool(learn_store.active(db, who, client) and learn_store.settings(db, who)["enabled"])
        return bool(paired(db, who, client))
    if current not in ("legacy", "managed") or provider not in ("flash", "astra"):
        return False
    if operation == "cloud":
        # Project briefs, old schedules and fragment review retain their independent,
        # originally bound consents. Only a managed batch needs the next capability.
        return bool(client or topic)
    if operation != "global_cloud" or current != "managed":
        return False
    if provider not in json.loads(policy["providers"]):
        return False
    if client is None:
        return True
    key = paired(db, who, client)
    return bool(key and json.loads(policy["sources"]).get(client) == key)


def bindings(queue, who, requested):
    import keeper_state

    available = queue.providers_for(who)
    return {
        k: keeper_state.binding({k: available[k]})
        for k in sorted(requested)
        if k in ("flash", "astra") and k in available
    }


def cloud_allowed(db, who, queue, provider, events):
    """Verify the whole bounded batch at dispatch, after return and when reading.

    Never infer permission from a note's free-form 'client' label or from a Studio
    session. A separate, fixed set of verified migration receipts can be
    approved explicitly. Unattributed history stays local.
    """
    import automation_existing
    import managed_evidence
    import memory_events

    events = list(events)
    if not events or not allows(db, who, "global_cloud", provider=provider):
        return False
    policy = record(db, who)
    if bindings(queue, who, [provider]).get(provider) != json.loads(policy["providers"])[provider]:
        return False
    for item in events:
        if item.get("generation", policy["generation"]) != policy["generation"]:
            return False
        client = item.get("client")
        if item.get("source") == "historical":
            if not automation_existing.allowed(db, who, item, policy["generation"]):
                return False
        elif (not client or not allows(db, who, "global_cloud", client=client, provider=provider)
              or not memory_events.source_live(db, who, item)):
            return False
        if db.execute(
            "SELECT 1 FROM agent_private WHERE project=? AND owner=? AND note=?", (*who, item["note"])
        ).fetchone():
            return False
        # An exception owns the route even when both paths use the same
        # provider. Recheck actual revisions before discovery has indexed them.
        if managed_evidence.has_brief(db, who, item):
            return False
    return True
