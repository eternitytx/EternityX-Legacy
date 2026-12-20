"""Private fixed counters for host callbacks. Never accept text or identifiers as events."""

import base64
from contextlib import closing, contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import struct
import sys
import time


FIELDS = ("started", "finished", "skipped", "blocked", "identity", "waiting", "queued", "offline",
          "replayed", "accepted", "duplicate", "filtered", "disabled", "expired", "error", "pending")
_GAUGES = ("waiting", "pending")
_DETAILS = {
    # Detail labels stay local. Only fixed aggregates may leave the host.
    "missing_session": "identity", "missing_turn": "identity", "invalid_identifier": "identity",
    "profile_mismatch": "identity", "metadata_absent": "identity", "metadata_unsafe": "identity",
    "metadata_busy": "identity", "metadata_query": "identity", "metadata_unavailable": "identity",
    "metadata_no_row": "identity", "metadata_incomplete": "identity", "metadata_child": "identity",
    "metadata_source": "identity", "metadata_rejected": "identity", "author_mismatch": "identity",
    "ended": None, "sync_ineligible": None, "end_without_sync": None,
    "outside_scope": "identity", "unverified": "identity", "restricted": "identity",
    "unmatched": "skipped", "interrupted": "skipped", "no_candidate": "skipped",
    "refused": "blocked", "session_paused": "blocked", "policy": "filtered",
    "stale_grant": "filtered", "rejected": "filtered", "queue_full": "error",
    "branch_uncertain": "filtered", "branch_unsupported": "filtered",
    "storage_error": "error", "worker_error": "error", "delivery_error": "error",
    "disconnected": "offline", "status_retry": "offline",
}
# Wire order is fixed. Never infer a cause from legacy unverified counts.
_REASONS = {
    "missing_event": ("missing_session", "missing_turn", "invalid_identifier"),
    "untrusted": ("restricted", "author_mismatch", "metadata_child", "metadata_source",
                  "metadata_rejected", "metadata_unsafe"),
    "unavailable": ("metadata_absent", "metadata_busy", "metadata_query", "metadata_unavailable",
                    "metadata_no_row", "metadata_incomplete"),
    "scope": ("outside_scope", "profile_mismatch"),
    "unqualified": ("no_candidate",),
    "incomplete": ("end_without_sync", "sync_ineligible", "unmatched", "interrupted"),
    "branch": ("branch_uncertain", "branch_unsupported"),
    "consent": ("refused", "session_paused"),
}
_V2 = struct.Struct(">24I")
_COUNTERS = (set(FIELDS) - set(_GAUGES)) | set(_DETAILS)
_MAX = 2**31 - 1
_HEX = re.compile(r"[0-9a-f]{64}")
_NUMBER = re.compile(r"0|[1-9][0-9]{0,9}")
_ERRORS = (AttributeError, OSError, ValueError, KeyError, RuntimeError, TypeError, sqlite3.Error)


def location(api, name):
    return api.path.parent / ("." + api.path.name + ".learning") / name


@contextmanager
def database(path, *, readonly=False, timeout=.008):
    """Apply identical ownership and link checks to both local files."""
    if readonly and not path.exists():
        yield None
        return
    parent = path.parent.parent.stat()
    if parent.st_uid != os.geteuid() or parent.st_mode & 0o022:
        raise PermissionError("Unsafe profile directory")
    if not readonly:
        path.parent.mkdir(mode=0o700, exist_ok=True)
    folder = path.parent.lstat()
    if not stat.S_ISDIR(folder.st_mode) or folder.st_uid != os.geteuid() or folder.st_mode & 0o077:
        raise PermissionError("Unsafe delivery directory")
    mode = os.O_RDONLY if readonly else os.O_CREAT | os.O_RDWR
    fd = os.open(path, mode | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("Unsafe delivery database")
    finally:
        os.close(fd)
    target = path.absolute().as_uri() + "?mode=ro" if readonly else path
    with closing(sqlite3.connect(target, timeout=timeout, uri=readonly)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        yield db


def record(api, *events, count=1):
    """Best effort only. A disabled client or full disk never holds up a turn."""
    try:
        if not api.learning or api.startup or type(count) is not int or not 0 < count <= _MAX:
            return
        if not events or any(name not in _COUNTERS for name in events):
            return
        names = [key for name in events for key in (name, _DETAILS.get(name)) if key]
        minute = int(time.time() // 60)
        with database(location(api, "activity.sqlite")) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS counts(
                name TEXT PRIMARY KEY, generation TEXT, total INTEGER, minute INTEGER)""")
            # A late callback from a rotated profile must not reset its replacement.
            if db.execute("SELECT 1 FROM counts WHERE generation<>? LIMIT 1", (api.generation,)).fetchone():
                if type(api)(api.path).generation != api.generation:
                    return
                db.execute("DELETE FROM counts")
            db.executemany("""INSERT INTO counts VALUES(?,?,?,?) ON CONFLICT(name)
                DO UPDATE SET total=min(2147483647,counts.total+excluded.total),minute=excluded.minute""",
                ((key, api.generation, count, minute) for key in names))
    except _ERRORS:
        pass


def snapshot(api):
    """No cleanup, credential checks over the network, or content reads."""
    totals = dict.fromkeys(FIELDS, 0)
    details, last = {}, {}
    if api.learning and not api.startup:
        with database(location(api, "activity.sqlite"), readonly=True) as db:
            if db is not None:
                for name, total, minute in db.execute(
                    "SELECT name,total,minute FROM counts WHERE generation=?", (api.generation,)
                ):
                    if (name not in _COUNTERS or type(total) is not int or not 0 <= total <= _MAX
                            or type(minute) is not int or not 0 <= minute <= _MAX):
                        continue
                    (totals if name in FIELDS else details)[name] = total
                    last[name] = minute
        with database(location(api, "pending.sqlite"), readonly=True) as db:
            if db is not None:
                db.execute("BEGIN")
                if db.execute("SELECT 1 FROM profile WHERE generation=?", (api.generation,)).fetchone():
                    totals["pending"] = db.execute("SELECT count(*) FROM jobs").fetchone()[0]
                    totals["waiting"] = db.execute("SELECT count(*) FROM staged").fetchone()[0]
    return dict(enabled=api.learning and not api.startup, paired=bool(api.learning_proof),
                observed=bool(last), counts=totals, detail=details, last_minute=last)


def _signature(prefix, verifier, version="v1"):
    message = ("recall-activity-" + version + ":" + prefix).encode("ascii")
    return hmac.digest(verifier.encode("ascii"), message, "sha256").hex()


def _turn_mac(verifier, prefix, query, branch, limit):
    # Bind this one read to the exact request. Never store the MAC or a prompt fingerprint.
    data = json.dumps(["recall-turn-v1", prefix, query, branch, limit], separators=(",", ":"))
    return hmac.digest(verifier.encode("ascii"), data.encode(), "sha256").hex()


def turn_header(api, turn, body):
    """The delivery IDs are already opaque per-installation HMACs. No session or turn ID on the wire."""
    from .delivery import tag, identifier

    channel, session, number = turn
    if (channel not in ("codex", "hermes") or not identifier(session) or not identifier(number)
            or not api.learning or not api.learning_proof or not _HEX.fullmatch(api.learning_proof)):
        return None
    key = tag(api, channel, session, number)
    complete = tag(api, "learning", channel, key, "complete")
    immediate = tag(api, "learning", channel, key, "user") if channel == "codex" else "-"
    prefix = f"1.{int(time.time() * 1000)}.{channel}.{immediate}.{complete}"
    verifier = hashlib.sha256(api.learning_proof.encode("ascii")).hexdigest()
    return prefix + "." + _turn_mac(verifier, prefix, body["query"], body.get("branch", ""), body["limit"])


def verify_turn(value, verifier, channel, query, branch, limit, now):
    if not value or len(value) > 240 or not value.isascii():
        return None
    prefix, _, mac = value.rpartition(".")
    fields = prefix.split(".")
    if (len(fields) != 5 or fields[0] != "1" or fields[2] != channel
            or not re.fullmatch(r"[0-9]{13}", fields[1]) or abs(now - int(fields[1]) / 1000) > 120
            or not _HEX.fullmatch(fields[4]) or not _HEX.fullmatch(mac)):
        return None
    if not (channel == "codex" and _HEX.fullmatch(fields[3]) and fields[3] != fields[4]
            or channel == "hermes" and fields[3] == "-"):
        return None
    if hmac.compare_digest(mac, _turn_mac(verifier, prefix, query, branch, limit)):
        return fields[3], fields[4]
    return None


def _packed(values):
    return base64.urlsafe_b64encode(_V2.pack(*values)).decode("ascii")


def header(api):
    """Only an already permitted request may carry a snapshot. Never a bearer proof."""
    try:
        if not api.learning or not api.learning_proof or not _HEX.fullmatch(api.learning_proof):
            return None
        data = snapshot(api)
        if not data["observed"]:
            return None
        counts = [data["counts"][key] for key in FIELDS]
        reasons = [min(_MAX, sum(data["detail"].get(k, 0) for k in keys)) for keys in _REASONS.values()]
        minute = str(int(time.time() // 60))
        if any(reasons):
            version = "v2"
            prefix = ".".join((version, minute, _packed(counts + reasons)))
        else:
            version = "v1"
            prefix = ".".join((version, minute, *map(str, counts)))
        verifier = hashlib.sha256(api.learning_proof.encode("ascii")).hexdigest()
        return prefix + "." + _signature(prefix, verifier, version)
    except _ERRORS:
        return None


def decode_activity(value, verifier, now=None):
    """Server-side validation. A valid report conveys no access or learning rights."""
    if (not isinstance(value, str) or len(value) > 320 or not isinstance(verifier, str)
            or not _HEX.fullmatch(verifier)):
        return None
    parts = value.split(".")
    version = parts[0]
    if version == "v2":
        if (len(parts) != 4 or not _NUMBER.fullmatch(parts[1])
                or not re.fullmatch(r"[A-Za-z0-9_-]{128}", parts[2])):
            return None
    elif (version != "v1" or len(value) > 270 or len(parts) != len(FIELDS) + 3
          or any(not _NUMBER.fullmatch(part) for part in parts[1:-1])):
        return None
    minute = int(parts[1])
    current = time.time() if now is None else now
    if (abs(minute - int(current // 60)) > 5 or not _HEX.fullmatch(parts[-1])
            or not hmac.compare_digest(parts[-1], _signature(value.rsplit(".", 1)[0], verifier, version))):
        return None
    if version == "v2":
        # Exactly 128 URL-safe characters encode 96 bytes, with no padding.
        counts = _V2.unpack(base64.urlsafe_b64decode(parts[2]))
        if _packed(counts) != parts[2]:
            return None
    else:
        counts = tuple(map(int, parts[2:-1]))
    if max(counts) > _MAX:
        return None
    result = dict(zip(FIELDS, counts), minute=minute)
    if version == "v2":
        result["reasons"] = dict(zip(_REASONS, counts[len(FIELDS):]))
    return result


if __name__ == "__main__":
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from recall.client import Recall

        if len(sys.argv) != 2:
            raise ValueError
        print(json.dumps(snapshot(Recall(sys.argv[1])), sort_keys=True))
    except Exception:
        print('{"error":"unavailable"}')
        sys.exit(1)
