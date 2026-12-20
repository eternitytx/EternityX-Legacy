"""Inherit only the authenticated member's existing, independently gated capabilities."""
import json
import re

import automation_policy as policy
import learn_store
from memory import digest, stamp


def installed(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='device_clients'").fetchone())


def _child(db, client):
    if installed(db):
        return db.execute("SELECT * FROM device_clients WHERE client=?", (client,)).fetchone()


def check_channel(db, client, channel, enrolling):
    """A generic device cannot be relabelled as a personal host via old invite APIs."""
    if enrolling or not _child(db, client):
        return
    saved = db.execute("SELECT channel FROM learn_clients WHERE client=?", (client,)).fetchone()
    if not saved or saved[0] != channel:
        raise PermissionError("设备的学习通道需与首次安装一致。")


def _sources(db, who, updates):
    row = policy.record(db, who)
    if not row or row["mode"] != "managed" or not json.loads(row["providers"]):
        return
    sources = json.loads(row["sources"])
    for uid in updates:
        key = policy._pair_binding(db, who, uid, dormant=True)
        if key:
            sources[uid] = key
    db.execute("UPDATE automation_modes SET sources=?,updated=? WHERE project=? AND owner=?",
               (json.dumps(sources), stamp(), *who))


def before_resume(db, who):
    """Only rebind source IDs still opted in immediately before a global epoch rotation."""
    row = policy.record(db, who)
    if not row or row["mode"] != "managed" or not installed(db):
        return []
    return [uid for uid, key in json.loads(row["sources"]).items()
            if key and _child(db, uid) and policy._pair_binding(db, who, uid, dormant=True) == key]


def rotate(db, who, client, proof):
    """Invalidate previous proofs without unpausing a client or granting a disabled provider."""
    inherited = client in before_resume(db, who)
    learn_store.cancel(db, who, client)
    db.execute("""UPDATE learn_installations SET verifier=?,created=?
                  WHERE client=? AND project=? AND owner=?""", (digest(proof), stamp(), client, *who))
    learn_store.bump(db, who)
    if inherited:
        _sources(db, who, [client])


def enroll(db, who, client, info, proof):
    """Called once after inserting a derived client, in the same transaction."""
    child = _child(db, client)
    writer = learn_store.writer(db, who, client)
    channel = info["channel"]
    if (not child or not writer or not writer["network"] or writer["auto"]
            or channel not in ("codex", "hermes", "mcp")
            or ("channel" in child.keys() and child["channel"] != channel)):
        raise PermissionError("需要本人当前空间的独立设备客户端。")
    if channel != "mcp":
        if not isinstance(proof, str) or not re.fullmatch("[a-f0-9]{64}", proof):
            raise PermissionError("安装凭据无效。")
        if db.execute("SELECT 1 FROM learn_clients WHERE client=?", (client,)).fetchone():
            return
        names = []
        for field in ("computer", "program", "agent"):
            value = info.get(field, "").strip()
            names.append(value if len(value) <= 60 and learn_store.safe(value) else "")
        device = names[0]
        if not re.fullmatch(r"[\w ().@+-]{1,60}", device):
            device = "设备-" + client[-8:]
        # Per-installation opt-in is dormant while the owner's master switch is off.
        learn_store.bind(db, who, client, True, channel, device, enrolling=True)
        learn_store.pin(db, who, client, proof)
        db.execute("INSERT INTO learn_source_names VALUES(?,?,?,?)", (client, *names))
        _sources(db, who, [client])
    # This is a per-client preference. keeper_state.permitted independently
    # requires the current global switch and the exact provider binding.
    db.execute("INSERT OR IGNORE INTO keeper_grants VALUES(?,?,?,?)", (*who, client, stamp()))
