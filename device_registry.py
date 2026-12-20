"""Device bootstrap credentials. Caller owns the write transaction and Studio ACL."""
import base64
import hmac
import json
import re
import secrets
import sqlite3
import time
import unicodedata

from adapters.recall.client import blocked
from memory import digest, new_id, stamp


# Store connections do not require PRAGMA foreign_keys. Delete actual client
# rows so existing network, learning and policy revocation hooks also run.
SCHEMA = """
CREATE TABLE IF NOT EXISTS device_keys(
    id TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL, label TEXT NOT NULL,
    installation TEXT NOT NULL DEFAULT '', computer TEXT NOT NULL DEFAULT '',
    system TEXT NOT NULL DEFAULT '', hardware TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL, last_seen TEXT NOT NULL DEFAULT '', disabled TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS devices_by_owner ON device_keys(project,owner);
-- Presentation only. Legacy connectors keep their own credential, policy and
-- pairing. Their presence on the same installation grants no new access.
CREATE TABLE IF NOT EXISTS device_locations(
    client TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL, host TEXT NOT NULL,
    computer TEXT NOT NULL, system TEXT NOT NULL, hardware TEXT NOT NULL,
    harness TEXT NOT NULL, program TEXT NOT NULL, agent TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS locations_by_owner ON device_locations(project,owner);
CREATE TRIGGER IF NOT EXISTS device_location_removed AFTER DELETE ON clients BEGIN
    DELETE FROM device_locations WHERE client=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS device_location_rotated AFTER UPDATE OF hash,project,user ON clients BEGIN
    DELETE FROM device_locations WHERE client=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS device_location_departure AFTER DELETE ON members BEGIN
    DELETE FROM device_locations WHERE project=OLD.project AND owner=OLD.user;
END;
-- Purpose confirmed by the owner is weaker than an installation receipt.
-- Keep these labels separate. No device identity, enrollment or consent is implied.
CREATE TABLE IF NOT EXISTS device_labels(
    client TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL, bucket TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('declared','operator')), computer TEXT NOT NULL, harness TEXT NOT NULL,
    assigned TEXT NOT NULL, prior_count INTEGER NOT NULL, prior_last TEXT NOT NULL,
    last_ok INTEGER NOT NULL DEFAULT 0, transport TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS device_labels_owner ON device_labels(project,owner);
CREATE TRIGGER IF NOT EXISTS device_label_removed AFTER DELETE ON clients BEGIN
    DELETE FROM device_labels WHERE client=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS device_label_rotated AFTER UPDATE OF hash,project,user ON clients BEGIN
    DELETE FROM device_labels WHERE client=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS device_label_revoked AFTER DELETE ON network_grants BEGIN
    DELETE FROM device_labels WHERE client=OLD.client_id;
END;
CREATE TRIGGER IF NOT EXISTS device_label_departure AFTER DELETE ON members BEGIN
    DELETE FROM device_labels WHERE project=OLD.project AND owner=OLD.user;
END;
CREATE TRIGGER IF NOT EXISTS device_label_located AFTER INSERT ON device_locations BEGIN
    DELETE FROM device_labels WHERE client=NEW.client;
END;
CREATE TABLE IF NOT EXISTS device_clients(
    client TEXT PRIMARY KEY, device TEXT NOT NULL, slot TEXT NOT NULL,
    program TEXT NOT NULL, version TEXT NOT NULL, agent TEXT NOT NULL, channel TEXT NOT NULL,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, UNIQUE(device,slot)
);
CREATE TRIGGER IF NOT EXISTS device_client_removed AFTER DELETE ON device_clients BEGIN
    UPDATE device_keys SET disabled=json_insert(disabled,'$[#]',OLD.slot) WHERE id=OLD.device;
    DELETE FROM clients WHERE id=OLD.client;
END;
CREATE TRIGGER IF NOT EXISTS device_removed AFTER DELETE ON device_keys BEGIN
    DELETE FROM device_clients WHERE device=OLD.id;
    DELETE FROM clients WHERE id=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS device_credential_removed AFTER DELETE ON clients BEGIN
    DELETE FROM device_keys WHERE id=OLD.id;
    DELETE FROM device_clients WHERE client=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS device_root_off AFTER DELETE ON network_grants
WHEN EXISTS(SELECT 1 FROM clients WHERE id=OLD.client_id) BEGIN
    DELETE FROM device_keys WHERE id=OLD.client_id;
END;
CREATE TRIGGER IF NOT EXISTS device_departure AFTER DELETE ON members BEGIN
    DELETE FROM device_keys WHERE project=OLD.project AND owner=OLD.user;
END;
"""

_FIELDS = ("computer", "system", "hardware", "program", "version", "agent", "channel", "profile")
_INVALID = "设备授权已失效或不可用"


def _display(value):
    if (not isinstance(value, str) or len(value) > 60 or not value.isprintable()
            or "rka_" in value or blocked(value)):
        raise ValueError("设备信息须为不含凭据的短文本")
    return value.strip()


def _info(data):
    if not isinstance(data, dict) or set(data) - {"installation", *_FIELDS}:
        raise ValueError("设备字段无效")
    installation = data.get("installation")
    if not isinstance(installation, str) or not re.fullmatch("[0-9a-f]{32}", installation):
        raise ValueError("安装标识无效")
    info = {k: _display(data.get(k, "")) for k in _FIELDS}
    if not info["program"] or info["channel"] not in ("codex", "hermes", "mcp"):
        raise ValueError("请输入程序名称及有效通道")
    return dict(info, installation=installation)


def _rows(db, sql, args):
    cursor = db.execute(sql, args)
    fields = [d[0] for d in cursor.description]
    return (dict(zip(fields, row)) for row in cursor)


def _insert(db, who, uid, token, label, access, now):
    db.execute("""INSERT INTO clients(id,hash,project,user,client,access,private,auto,expires,created)
                  VALUES(?,?,?,?,?,?,?,0,0,?)""",
               (uid, digest(token), *who, label, access, int(access == "write"), now))
    db.execute("INSERT INTO network_grants(client_id) VALUES(?)", (uid,))


def create(db, who, label=""):
    label = _display(label)
    if not db.execute("SELECT 1 FROM members WHERE project=? AND user=?", who).fetchone():
        raise PermissionError(_INVALID)
    uid, token, now = new_id(), "rka_" + secrets.token_urlsafe(33), stamp()
    _insert(db, who, uid, token, "Device root " + uid[:16], "read", now)
    db.execute("INSERT INTO device_keys(id,project,owner,label,created) VALUES(?,?,?,?,?)",
               (uid, *who, label, now))
    return dict(id=uid, token=token)


def installed(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='device_keys'").fetchone())


def is_root(db, uid):
    return bool(db.execute("SELECT 1 FROM device_keys WHERE id=?", (uid,)).fetchone())


def _root(db, who, uid):
    root = next(_rows(db, """SELECT d.*,c.hash FROM device_keys d
        JOIN clients c ON c.id=d.id AND c.user=d.owner AND c.project=d.project
        JOIN members m ON m.user=d.owner AND m.project=d.project
        JOIN network_grants g ON g.client_id=c.id
        WHERE d.project=? AND d.owner=? AND d.id=? AND c.access='read' AND c.private=0
          AND c.auto=0 AND (c.expires=0 OR c.expires>?)""", (*who, uid, time.time())), None)
    if root is None:
        raise PermissionError(_INVALID)
    return root


def rotate(db, who, uid):
    root = _root(db, who, uid)
    token = "rka_" + secrets.token_urlsafe(33)
    # Keep identity, names and opt-outs, including per-program revocations.
    # Replace every verifier in one transaction, so no old token remains usable.
    for client, channel in db.execute(
        "SELECT client,channel FROM device_clients WHERE device=?", (uid,)
    ).fetchall():
        key, proof = _derive(token, root["installation"], client, channel)
        db.execute("UPDATE clients SET hash=? WHERE id=? AND project=? AND user=?",
                   (digest(key), client, *who))
        if proof:
            import device_policy
            device_policy.rotate(db, who, client, proof)
    db.execute("UPDATE clients SET hash=? WHERE id=?", (digest(token), uid))
    return dict(id=uid, token=token)


def revoke(db, who, uid):
    if not db.execute("DELETE FROM device_keys WHERE project=? AND owner=? AND id=?", (*who, uid)).rowcount:
        raise PermissionError(_INVALID)


def _host_id(who, installation):
    """An opaque grouping key scoped to this member and space. Never a credential."""
    return digest(json.dumps(["studio-host-v1", *who, installation]))[:32] if installation else ""


def label_legacy(db, who, ids, *, computer="", harness="", operator_root=None):
    """Local operator only. Explicit full IDs select credentials, never their names.

    The old search log identifies a label, not a credential. Keep its pre-cutover
    total on the display group, even if one credential is subsequently revoked.
    """
    if not db.in_transaction or not ids or len(set(ids)) != len(ids):
        raise ValueError("请指定独立的旧凭证")
    if operator_root is not None:
        from http_key import LABEL
        from local_keys import identity
        from vault import read_private
        owner, project = identity(operator_root)
        record = json.loads(read_private(operator_root / "config" / "http-client.json"))
        if (project, owner) != who or list(ids) != [record["id"]] or computer or harness:
            raise PermissionError(_INVALID)
        kind = "operator"
    else:
        kind = "declared"
        computer = _display(computer)
        if not computer or harness not in ("codex", "hermes", "mcp"):
            raise ValueError("请核对设备和客户端用途")
    labels = set()
    for uid in ids:
        row = db.execute("""SELECT c.client,c.auto FROM clients c
            JOIN members m ON m.project=c.project AND m.user=c.user
            JOIN network_grants g ON g.client_id=c.id
            WHERE c.id=? AND c.project=? AND c.user=? AND c.private=1 AND c.access='write'
            AND (c.expires=0 OR c.expires>?)
            AND NOT EXISTS(SELECT 1 FROM device_clients WHERE client=c.id)
            AND NOT EXISTS(SELECT 1 FROM device_locations WHERE client=c.id)
            AND NOT EXISTS(SELECT 1 FROM device_labels WHERE client=c.id)""",
            (uid, *who, time.time())).fetchone()
        if not row or (kind == "operator" and (row[0] != LABEL or row[1])):
            raise PermissionError(_INVALID)
        labels.add(row[0])
    if len(labels) != 1:
        raise ValueError("不同名称的历史记录不能合并统计")
    assigned, bucket = stamp(), new_id()
    count, latest = db.execute("""SELECT count(*),coalesce(max(at),'') FROM calls
        WHERE project=? AND user=? AND client=? AND at<=?""", (*who, labels.pop(), assigned)).fetchone()
    db.executemany("""INSERT INTO device_labels
        (client,project,owner,bucket,kind,computer,harness,assigned,prior_count,prior_last)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
        [(uid, *who, bucket, kind, computer, harness, assigned, count, latest) for uid in ids])


def note_success(store, actor, transport, when):
    """Keep a single time and transport on explicitly labeled legacy credentials."""
    try:
        with store.db() as db:
            db.execute("PRAGMA busy_timeout=60")
            # No write transaction on normal clients. A rotation/revoke races
            # safely because its trigger removes the label in the same commit.
            args = (actor["id"], actor["project"], actor["user"])
            if not db.execute("""SELECT 1 FROM device_labels
                    WHERE client=? AND project=? AND owner=? AND last_ok<?""", (*args, when)).fetchone():
                return
            db.execute("""UPDATE device_labels SET last_ok=?,transport=?
                WHERE client=? AND project=? AND owner=? AND last_ok<?
                AND EXISTS(SELECT 1 FROM clients WHERE id=device_labels.client AND hash=?)""",
                (when, transport, *args, when, actor["hash"]))
    except (sqlite3.Error, OSError):
        # Activity is best effort. Never disturb the original response.
        pass


def locate_existing(db, who, uid, info, *, challenge, response):
    """Local migration of an existing private connector, never exposed via HTTP.

    The operator checks a fresh challenge against the installed profile. Names,
    even if identical, have no role in matching or authorization.
    """
    if not db.in_transaction or not isinstance(challenge, bytes) or len(challenge) != 32:
        raise ValueError("请核对安装标识与验证记录")
    item = _info(info)
    row = db.execute("""SELECT c.hash FROM clients c JOIN members m
        ON m.project=c.project AND m.user=c.user
        WHERE c.id=? AND c.project=? AND c.user=? AND c.private=1
        AND c.access IN ('read','write') AND (c.expires=0 OR c.expires>?)
        AND NOT EXISTS(SELECT 1 FROM device_clients WHERE client=c.id)
        AND NOT EXISTS(SELECT 1 FROM device_keys WHERE id=c.id)""", (uid, *who, time.time())).fetchone()
    if not row or not isinstance(response, bytes) or not hmac.compare_digest(
            hmac.digest(bytes.fromhex(row[0]), challenge, "sha256"), response):
        raise PermissionError(_INVALID)
    host = _host_id(who, digest(item["installation"]))
    previous = db.execute("SELECT host FROM device_locations WHERE client=?", (uid,)).fetchone()
    if previous and previous[0] != host:
        raise ValueError("此凭证已有其他设备记录，请先核对实际安装")
    db.execute("""INSERT INTO device_locations VALUES(?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(client) DO UPDATE SET computer=excluded.computer,system=excluded.system,
        hardware=excluded.hardware,harness=excluded.harness,program=excluded.program,agent=excluded.agent""",
        (uid, *who, host, item["computer"], item["system"], item["hardware"],
         item["channel"], item["program"], item["agent"]))


def with_hosts(db, who, clients):
    """Attach only visible membership-local metadata, preserving client IDs and order."""
    if not clients or not installed(db):
        return clients
    hosts = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='device_labels'").fetchone():
        for row in _rows(db, """SELECT l.client,l.bucket AS id,l.kind AS origin,l.computer,l.harness,
                    l.assigned,l.prior_count,l.prior_last,l.last_ok,l.transport
                FROM device_labels l JOIN clients c ON c.id=l.client AND c.project=l.project AND c.user=l.owner
                JOIN network_grants g ON g.client_id=c.id JOIN members m ON m.project=l.project AND m.user=l.owner
                WHERE l.project=? AND l.owner=? AND c.private=1 AND c.access='write'
                AND (c.expires=0 OR c.expires>?)""", (*who, time.time())):
            hosts[row.pop("client")] = row
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='device_locations'").fetchone():
        for r in _rows(db, """SELECT l.client,l.host AS id,l.computer,l.system,l.hardware,
                    l.harness,l.program,l.agent FROM device_locations l
                JOIN clients c ON c.id=l.client AND c.project=l.project AND c.user=l.owner
                JOIN members m ON m.project=l.project AND m.user=l.owner
                WHERE l.project=? AND l.owner=? AND c.private=1 AND (c.expires=0 OR c.expires>?)""",
                (*who, time.time())):
            hosts[r.pop("client")] = r
    for r in _rows(db, """SELECT a.client,d.installation,d.computer,d.system,d.hardware,
                a.channel AS harness,a.program,a.agent FROM device_keys d
            JOIN device_clients a ON a.device=d.id
            JOIN clients c ON c.id=a.client AND c.project=d.project AND c.user=d.owner
            JOIN members m ON m.project=d.project AND m.user=d.owner
            WHERE d.project=? AND d.owner=? AND c.private=1 AND (c.expires=0 OR c.expires>?)""",
            (*who, time.time())):
        r["id"] = _host_id(who, r.pop("installation"))
        hosts[r.pop("client")] = r
    for client in clients:
        if client["id"] in hosts:
            client["host"] = hosts[client["id"]]
    return clients


def listing(db, who):
    devices = list(_rows(db, """SELECT d.id,d.label,d.computer,d.system,d.hardware,d.created,d.last_seen,d.installation
        FROM device_keys d JOIN members m ON m.project=d.project AND m.user=d.owner
        WHERE d.project=? AND d.owner=? ORDER BY d.created DESC,d.id""", who))
    for device in devices:
        device["host_id"] = _host_id(who, device.pop("installation"))
        device["clients"] = list(_rows(db, """SELECT d.client AS id,d.program,d.version,d.agent,
            d.channel,d.first_seen,d.last_seen FROM device_clients d JOIN clients c ON c.id=d.client
            WHERE d.device=? AND c.project=? AND c.user=? ORDER BY d.first_seen,d.client""",
            (device["id"], *who)))
    return devices


def _derive(token, installation, uid, channel):
    # Distinct domains; neither the client credential nor a proof yields the root.
    def mac(domain):
        data = f"recall-device-v1/{domain}/{installation}/{uid}/{channel}".encode()
        return hmac.digest(token.encode(), data, "sha512")

    key = "rka_" + base64.urlsafe_b64encode(mac("client")[:33]).decode()
    proof = "" if channel == "mcp" else mac("learning")[:32].hex()
    return key, proof


def connect(db, actor, token, info):
    who = actor["project"], actor["user"]
    root = _root(db, who, actor["id"])
    if (not isinstance(token, str) or not re.fullmatch(r"rka_[a-zA-Z0-9_-]{44}", token)
            or not hmac.compare_digest(root["hash"], digest(token))):
        raise PermissionError(_INVALID)
    info = _info(info)
    installation = digest(info["installation"])
    if root["installation"] and not hmac.compare_digest(root["installation"], installation):
        raise PermissionError("此密钥已绑定其他安装")
    channel = info["channel"]
    program = unicodedata.normalize("NFKC", info["profile"] or info["program"]).casefold()
    slot = digest(channel + "/" + program)
    if slot in json.loads(root["disabled"]):
        raise PermissionError(_INVALID)
    now = stamp()
    prior = db.execute("SELECT client,program,agent FROM device_clients WHERE device=? AND slot=?",
                       (root["id"], slot)).fetchone()
    uid = prior[0] if prior else new_id()
    child, proof = _derive(token, installation, uid, channel)
    if prior:
        # No client update and no enrollment on reconnect, even after a pause.
        if not db.execute("""SELECT 1 FROM clients c JOIN network_grants g ON g.client_id=c.id
            WHERE c.id=? AND c.project=? AND c.user=? AND c.hash=? AND c.access='write'
              AND c.private=1 AND (c.expires=0 OR c.expires>?)""",
            (uid, *who, digest(child), time.time())).fetchone():
            raise PermissionError(_INVALID)
        # The host may only reveal its real name on initialize. Respect manual Studio edits.
        if channel != "mcp" and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='learn_source_names'"
        ).fetchone():
            import learn_store
            for field, previous in (("program", prior[1]), ("agent", prior[2])):
                if info[field] and learn_store.safe(info[field]):
                    db.execute(f"UPDATE learn_source_names SET {field}=? WHERE client=? AND {field}=?",
                               (info[field], uid, previous))
        db.execute("""UPDATE device_clients SET program=?,version=?,agent=?,last_seen=?
                      WHERE client=?""", (info["program"], info["version"], info["agent"], now, uid))
    else:
        import device_policy

        _insert(db, who, uid, child, "Device " + channel + " " + uid[:16], "write", now)
        db.execute("""INSERT INTO device_clients(client,device,slot,program,version,agent,channel,
                      first_seen,last_seen) VALUES(?,?,?,?,?,?,?,?,?)""",
                   (uid, root["id"], slot, info["program"], info["version"], info["agent"], channel, now, now))
        device_policy.enroll(db, who, uid, info, proof)
    db.execute("""UPDATE device_keys SET installation=?,computer=?,system=?,hardware=?,last_seen=?
                  WHERE id=?""", (installation, info["computer"], info["system"], info["hardware"], now, root["id"]))
    return dict(token=child, learning_proof=proof, client=uid, user=who[1], project=who[0], channel=channel)
