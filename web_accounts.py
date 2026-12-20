"""Personal Studio accounts for existing members. Never create a user or membership here."""
import hmac
import re
import secrets
import threading
import time

from memory import digest, stamp
from web_access import binding, checked_password, derive, verify_password

SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_accounts(
    user TEXT PRIMARY KEY, home TEXT NOT NULL, salt TEXT NOT NULL, digest TEXT NOT NULL,
    recovery TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS studio_member_removed AFTER DELETE ON members BEGIN
    DELETE FROM studio_accounts WHERE user=OLD.user AND home=OLD.project;
    DELETE FROM clients WHERE user=OLD.user AND project=OLD.project AND access='studio'
        AND client GLOB 'Studio Web member *';
END;
CREATE TRIGGER IF NOT EXISTS studio_account_removed AFTER DELETE ON studio_accounts BEGIN
    DELETE FROM clients WHERE user=OLD.user AND access='studio' AND client GLOB 'Studio Web member *';
END;
"""
HEX = re.compile(r"[0-9a-f]{64}")
PREFIX = "Studio Web member "


def require(ok):
    if not ok:
        raise PermissionError()


class Challenges:
    """Short-lived, single-use challenges, independent of the owner's setup channel."""
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}

    def issue(self):
        with self.lock:
            now = time.monotonic()
            self.pending = {k:v for k,v in self.pending.items() if v > now}
            if len(self.pending) >= 128:
                raise PermissionError()
            nonce = secrets.token_hex(32)
            self.pending[nonce] = now + 120
            return {"nonce": nonce}

    def take(self, nonce):
        with self.lock:
            require(self.pending.pop(nonce, 0) > time.monotonic())


def account(db, user):
    row = db.execute("""SELECT a.* FROM studio_accounts a JOIN members m
        ON m.user=a.user AND m.project=a.home AND m.role='owner' WHERE a.user=?""", (user,)).fetchone()
    if row:
        return dict(row, identity=binding(user, row["home"]))


def label(record):
    return PREFIX + record["salt"]


def session_label(store, token, owner):
    # The cookie is opaque. Bind its session to the current password generation AND membership.
    with store.db() as db:
        row = db.execute("""SELECT c.user,c.client,a.salt FROM clients c
            JOIN studio_accounts a ON a.user=c.user
            JOIN members m ON m.user=c.user AND m.project=c.project
            JOIN members home ON home.user=c.user AND home.project=a.home AND home.role='owner'
            WHERE c.hash=? AND c.access='studio' AND c.private=1 AND c.user<>?""",
            (digest(token), owner)).fetchone()
        if row and row["client"] == label(row):
            return row["client"]


def login(store, owner, user, password):
    require(isinstance(user, str) and 0 < len(user) <= 64 and user != owner)
    with store.db() as db:
        record = account(db, user)
    if not record:
        # Do the same work for an unknown login without disclosing member names.
        verify_password(dict(identity="0"*64, salt="0"*32, digest="0"*64), password)
        raise PermissionError()
    verify_password(record, password)
    return record


def identify(db, access, data):
    """An active private kit or paired native profile, never a bare API token or a user name."""
    row = db.execute("""SELECT c.user,c.project,v.proof,i.verifier FROM clients c
        JOIN network_grants n ON c.id=n.client_id
        JOIN members m ON m.user=c.user AND m.project=c.project AND m.role='owner'
        LEFT JOIN learn_invites v ON v.client=c.id AND v.owner=c.user
            AND v.project=c.project AND v.expires>? AND v.channel IN ('codex','hermes')
        LEFT JOIN learn_installations i ON i.client=c.id AND i.owner=c.user AND i.project=c.project
        WHERE c.hash=? AND c.user<>? AND c.private=1 AND c.access='write'
          AND (c.expires=0 OR c.expires>?)""",
        (time.time(), data["fingerprint"], access.owner, time.time())).fetchone()
    require(row)
    message = ("Recall Studio member v1\n" + access.origin + "\n" + data["nonce"] + "\n" +
               data["fingerprint"] + "\n" + digest(data["password"])).encode()
    require(any(secret and hmac.compare_digest(
        hmac.digest(bytes.fromhex(secret), message, "sha256").hex(), data[field])
        for secret, field in ((row["proof"], "kit"), (row["verifier"], "paired"))))
    return row["user"], row["project"]


def enrollment(access, store, data):
    op = data.get("op")
    if op == "challenge" and set(data) == {"op"}:
        return access.challenges.issue()
    require(all(isinstance(v, str) for v in data.values()))
    common = {"op", "password", "confirm"}
    if op == "activate":
        fields = {"kit", "paired", "fingerprint", "nonce"}
        require(set(data) == common | fields and all(HEX.fullmatch(data[k]) for k in fields))
        access.challenges.take(data["nonce"])
        with store.db() as db:
            user, home = identify(db, access, data)
            require(not account(db, user))
        original = None
    else:
        require(op == "recover" and set(data) == common | {"user", "code"})
        user = data["user"]
        require(user != access.owner and re.fullmatch("rkr_[A-Za-z0-9_-]{43}", data["code"]))
        with store.db() as db:
            original = account(db, user)
        require(original and hmac.compare_digest(original["recovery"], digest(data["code"])))
        home = original["home"]
    return save(store, user, home, data, original,
                verify=lambda db: original or identify(db, access, data) == (user, home))


def save(store, user, home, data, original, verify):
    password = checked_password(data["password"], data["confirm"])
    require(not password.startswith("rkr_"))
    salt = secrets.token_hex(16)
    hashed = derive(password, salt, binding(user, home))
    code = "rkr_" + secrets.token_urlsafe(32)
    with store.db(True) as db:
        require(verify(db) and db.execute(
            "SELECT 1 FROM members WHERE user=? AND project=? AND role='owner'", (user, home)
        ).fetchone() and account(db, user) == original)
        if original:
            db.execute("DELETE FROM studio_accounts WHERE user=?", (user,))
        db.execute("INSERT INTO studio_accounts VALUES(?,?,?,?,?,?)",
                   (user, home, salt, hashed, digest(code), stamp()))
        record = account(db, user)
    return record, code


def change(store, access, actor, data):
    require(isinstance(data, dict) and set(data) == {"current", "password", "confirm"})
    original = login(store, access.owner, actor["user"], data["current"])
    require(actor["client"] == label(original))
    return save(store, actor["user"], original["home"], data, original,
                verify=lambda db: db.execute("""SELECT 1 FROM clients
                    WHERE id=? AND user=? AND access='studio' AND client=? AND expires>?""",
                    (actor["id"], actor["user"], label(original), time.time())).fetchone())


def local_eligible(db, owner, actor):
    """Only a launcher-authenticated Studio member in their own space can opt in locally."""
    return (actor["user"] != owner and actor["client"] == "Studio" and actor["private"]
            and db.execute("""SELECT 1 FROM clients c JOIN members m
                 ON c.project=m.project AND c.user=m.user AND m.role='owner'
                 WHERE c.id=? AND c.user=? AND c.project=? AND c.access='studio'
                   AND c.client='Studio' AND c.private=1 AND c.expires>?""",
                 (actor["id"], actor["user"], actor["project"], time.time())).fetchone()
            and not account(db, actor["user"]))
