"""Bounded local outbox for opted-in hosts. Never read chat or tool history."""

import hmac
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError

if __package__:
    from . import activity, turn_consent
    from .client import Recall
else:
    # Standalone worker, also when installed as a Hermes plugin. No site imports.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from recall import activity, turn_consent
    from recall.client import Recall


decode_activity = activity.decode_activity
TTL = 72 * 3600  # Match the maximum delivery age accepted by the server.
PERMIT_TTL = 12 * 3600
CONTEXT_TTL = 5 * 60
MAX_PENDING = 256
_DELAYS = (1, 4, 30, 120, 600, 3600)
_LEASE = 45


def tag(api, *parts):
    """Identifiers remain stable on replay, and are local to this credential."""
    data = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()
    return hmac.digest(api.scope.encode(), data, "sha256").hex()


def identifier(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable() and value == value.strip()


def _location(api):
    return activity.location(api, "pending.sqlite")


@contextmanager
def _transaction(api, create=False):
    path = _location(api)
    if not create and not path.exists():
        yield None
        return
    with activity.database(path, timeout=.18) as db:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("BEGIN IMMEDIATE")
        # A delayed writer or worker must never overwrite a newly selected profile.
        if Recall(api.path).generation != api.generation:
            yield None
            return
        db.execute("CREATE TABLE IF NOT EXISTS profile(generation TEXT PRIMARY KEY)")
        db.execute("""CREATE TABLE IF NOT EXISTS consent(
            slot INTEGER PRIMARY KEY CHECK(slot=1), epoch TEXT, received REAL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS turns(
            tag TEXT PRIMARY KEY, session TEXT, workspace TEXT, room INTEGER, ts INTEGER)""")
        db.execute("""CREATE TABLE IF NOT EXISTS staged(
            tag TEXT PRIMARY KEY, ts INTEGER, payload TEXT, mac TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY, turn TEXT, ts INTEGER, tries INTEGER, due INTEGER, payload TEXT, mac TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS context_refs(
            session TEXT PRIMARY KEY, workspace TEXT, turn TEXT, ts INTEGER, state TEXT,
            note TEXT, revision INTEGER, mac TEXT)""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS release_context AFTER DELETE ON jobs BEGIN
            DELETE FROM context_refs WHERE turn=OLD.turn AND state='bound'
                AND NOT EXISTS (SELECT 1 FROM jobs WHERE turn=OLD.turn);
        END""")
        # A separate singleton leaves databases from already installed clients compatible.
        # A NULL lease is a brief launch reservation, never a network operation.
        db.execute("""CREATE TABLE IF NOT EXISTS dispatch(
            slot INTEGER PRIMARY KEY CHECK(slot=1), job TEXT, lease TEXT, started INTEGER)""")
        if not api.learning or not db.execute("SELECT 1 FROM profile WHERE generation=?", (api.generation,)).fetchone():
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM dispatch")
            db.execute("DELETE FROM staged")
            db.execute("DELETE FROM context_refs")
            db.execute("DELETE FROM turns")
            db.execute("DELETE FROM consent")
            db.execute("DELETE FROM profile")
            if not api.learning:
                yield None
                return
            db.execute("INSERT INTO profile VALUES(?)", (api.generation,))
        now = int(time.time())
        db.execute("DELETE FROM context_refs WHERE ts<? OR ts>?", (now - CONTEXT_TTL, now))
        expired = db.execute("DELETE FROM jobs WHERE ts<? OR ts>?", (now - TTL, now + 120)).rowcount
        db.execute("DELETE FROM turns WHERE ts<? OR ts>?", (now - TTL, now + 120))
        expired += db.execute("DELETE FROM staged WHERE ts<? OR ts>?", (now - PERMIT_TTL, now + 120)).rowcount
        if expired:
            activity.record(api, "expired", count=expired)
        db.execute("DELETE FROM dispatch WHERE NOT EXISTS (SELECT 1 FROM jobs WHERE id=dispatch.job)")
        yield db


def discard_disabled(api):
    if not api.learning and _location(api).exists():
        with _transaction(api):
            pass


def forget_context(api, channel, session):
    """Invalid, denied or out-of-scope turns can only discard an earlier reference."""
    if not api.learning or not api.learning_proof or not identifier(session):
        return
    try:
        with _transaction(api) as db:
            if db is not None:
                db.execute("DELETE FROM context_refs WHERE session=?",
                           (turn_consent.session_tag(api, channel, session),))
    except (OSError, ValueError, sqlite3.Error):
        activity.record(api, "storage_error")


def _proof(api, ticket, state, note, revision, values):
    # The stage, old location and workspace are never stored as plaintext.
    return tag(api, "context-v1", api.generation, *ticket, state, note, revision, *values)


def begin_context(api, channel, session, turn, workspace, user):
    """Consume at the next verified turn, even when it is a different topic."""
    if not api.learning or not api.learning_proof:
        return None
    from .client import automatic_query
    from .learning import context_values, permitted_turn

    if (not identifier(turn) or not identifier(session) or not workspace or not permitted_turn(user)
            or channel == "codex" and api.learning_identity != "codex_desktop"):
        forget_context(api, channel, session)
        return None
    try:
        scope = turn_consent.session_tag(api, channel, session)
        where, key = tag(api, workspace), tag(api, channel, session, turn)
        values = context_values(user)
        query = not values and automatic_query(user)
        with _transaction(api, create=query) as db:
            if db is None:
                return None
            previous = db.execute("SELECT * FROM context_refs WHERE session=?", (scope,)).fetchone()
            if previous and previous[1:3] == (where, key):
                return previous[:4] if previous[4] == "reading" else None
            db.execute("DELETE FROM context_refs WHERE session=?", (scope,))
            if not turn_consent.permitted_tag(api, scope):
                return None
            if values and previous and previous[1] == where and previous[4] == "visible":
                note, rev, mac = previous[5:]
                if hmac.compare_digest(mac, _proof(api, previous[:4], "visible", note, rev, values[:2])):
                    ticket = (scope, where, key, previous[3])
                    sign = _proof(api, ticket, "bound", note, rev, values)
                    db.execute("INSERT INTO context_refs VALUES(?,?,?,?,?,?,?,?)",
                               (*ticket, "bound", note, rev, sign))
            elif query and db.execute("SELECT count(*) FROM context_refs").fetchone()[0] < MAX_PENDING:
                ticket = (scope, where, key, int(time.time()))
                db.execute("INSERT INTO context_refs VALUES(?,?,?,?,'reading','',0,'')", ticket)
                return ticket
    except (OSError, TypeError, ValueError, sqlite3.Error):
        activity.record(api, "storage_error")
    return None


def injected(api, ticket, receipt):
    """Called only at the host's successful return boundary, never on a timeout."""
    if not ticket or not receipt:
        return
    try:
        note, rev = receipt["note"], receipt["revision"]
        mac = _proof(api, ticket, "visible", note, rev, receipt["target"])
        with _transaction(api) as db:
            if db is not None and turn_consent.permitted_tag(api, ticket[0]):
                db.execute("""UPDATE context_refs SET state='visible',note=?,revision=?,mac=?
                    WHERE session=? AND workspace=? AND turn=? AND ts=? AND state='reading'""",
                    (note, rev, mac, *ticket))
    except (OSError, KeyError, TypeError, ValueError, sqlite3.Error):
        activity.record(api, "storage_error")


def _attach_context(api, session, turn, payload):
    """A hint for one matching fragment. The server still checks its live owner and revision."""
    if len(payload["items"]) != 1 or payload["items"][0]["origin"] != "user":
        return
    if __package__:
        from .learning import context_values
    else:
        from recall.learning import context_values
    values = context_values(payload["items"][0]["snippet"])
    if not values:
        return
    with _transaction(api) as db:
        if db is None:
            return
        ref = db.execute("SELECT * FROM context_refs WHERE session=? AND turn=? AND state='bound'",
                         (tag(api, "completed", session, turn), turn)).fetchone()
        if ref and hmac.compare_digest(ref[7], _proof(api, (session, *ref[1:4]), "bound", ref[5], ref[6], values)):
            payload["context_ref"] = dict(note=ref[5], revision=ref[6])


def wake(api):
    """Neither network latency nor a retry sleep belongs in a host hook."""
    env = {key: os.environ[key] for key in ("PATH", "LANG", "SSL_CERT_FILE", "SSL_CERT_DIR") if key in os.environ}
    try:
        # Concurrent host callbacks must not all spawn a worker during interpreter startup.
        with _transaction(api) as db:
            head = _due(db) if db is not None else None
            if not head:
                return
            now = int(time.time())
            if db.execute("SELECT 1 FROM dispatch WHERE job=? AND lease IS NULL AND started BETWEEN ? AND ?",
                          (head, now - 1, now)).fetchone():
                return
            db.execute("INSERT OR REPLACE INTO dispatch VALUES(1,?,NULL,?)", (head, now))
        process = subprocess.Popen(
            [sys.executable, "-I", "-B", "-S", str(Path(__file__).resolve()), str(api.path.resolve())],
            cwd=str(api.path.resolve().parent), env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True,
        )
        # Reap the child in long-running Hermes processes. A short-lived hook may exit first.
        threading.Thread(target=process.wait, daemon=True).start()
    except (OSError, RuntimeError, sqlite3.Error, ValueError, KeyError, TypeError):
        activity.record(api, "worker_error")  # Still durable for the next eligible turn.


def _due(db):
    # The original and its correction can arrive in different turns. A later
    # job must never bypass a leased or backed-off predecessor in this profile.
    row = db.execute("SELECT id,due FROM jobs ORDER BY rowid LIMIT 1").fetchone()
    return row[0] if row and row[1] <= time.time() else None


def after_query(api, query):
    """A successful ordinary lookup can resume an expired retry, even on a miss."""
    if not api.learning or api.startup:
        return
    try:
        if not _location(api).exists():
            return
        from .client import automatic_query
        from .learning import eligible_turn, permitted_turn

        if not automatic_query(query) or not permitted_turn(query) or eligible_turn(query):
            return
        with _transaction(api) as db:
            due = db is not None and _due(db)
        if due:
            wake(api)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error, ImportError):
        pass  # Keep an already authorized context result even when the queue is unavailable.


def _insert(db, api, channel, turn, phase, items, started, branch=""):
    if not items:
        return False
    if db.execute("SELECT count(*) FROM jobs").fetchone()[0] >= MAX_PENDING:
        activity.record(api, "queue_full")
        return False
    origins = ("user", "assistant") if phase == "complete" else (phase,)
    if len(items) > 3 or any(
        not isinstance(item, dict) or item.keys() != {"origin", "snippet"}
        or item["origin"] not in origins or not isinstance(item["snippet"], str)
        or not 2 <= len(item["snippet"]) <= 220 or not item["snippet"].isprintable()
        for item in items
    ):
        return False
    now = int(time.time())
    uid = tag(api, "learning", channel, turn, phase)
    payload = dict(event_id=uid, channel=channel, occurred_at=int(started), items=items)
    if branch:
        from .learning import branch_stage

        if any(branch_stage(**item) for item in items):
            payload["branch"] = branch  # MAC covers the checkout at capture, never at replay.
    # An acknowledgement belongs to subsequent turns only. Never stamp a
    # delayed Stop, a deferred Hermes sync or an existing retry with a fresh grant.
    marker = db.execute("SELECT epoch FROM consent WHERE received<?", (started,)).fetchone()
    if marker:
        payload["epoch"] = marker[0]
    raw = json.dumps(payload, ensure_ascii=False)
    return bool(db.execute("INSERT OR IGNORE INTO jobs VALUES(?,?,?,0,?,?,?)",
                           (uid, turn, int(started), now, raw, tag(api, api.generation, raw))).rowcount)


_REFUSED = re.compile(
    r"(?i)^(?:(?:对不起|抱歉|很抱歉|sorry|i(?:'m| am) sorry)[，,。!！. ]*)?"
    r"(?:(?:我)?(?:无法|不能|不可以|不会|拒绝)|(?:请求|任务|本轮)?(?:已取消|已中断|已拒绝)|"
    r"(?:i |we )?(?:cannot|can['’]t|won['’]t|refuse|am unable)|(?:turn |request )?(?:canceled|cancelled|aborted|interrupted))"
)


def _completed(assistant):
    return isinstance(assistant, str) and bool(assistant.strip()) and not _REFUSED.search(assistant.lstrip())


def _close(db, session):
    db.execute("DELETE FROM staged WHERE tag IN (SELECT tag FROM turns WHERE session=?)", (session,))
    db.execute("UPDATE turns SET room=0,workspace=NULL WHERE session=? AND workspace IS NOT NULL", (session,))


def cancel_session(api, channel, session):
    """Drop unsent work for this session, including rows from older clients."""
    if not identifier(session) or turn_consent.allowed(api, channel, session):
        return
    try:
        with _transaction(api) as db:
            if db is None:
                return
            for session_key in (tag(api, channel, session), turn_consent.session_tag(api, channel, session)):
                _close(db, session_key)
                db.execute("DELETE FROM context_refs WHERE session=?", (session_key,))
                db.execute("DELETE FROM jobs WHERE turn IN (SELECT tag FROM turns WHERE session=?)", (session_key,))
    except (OSError, ValueError, sqlite3.Error):
        pass  # The worker independently checks the private veto marker.


def _where(api, workspace, branch):
    base = tag(api, workspace)
    return base if branch == "" else base + "." + tag(api, "branch", branch)


def _scoped(api, channel, branch, items):
    """A missing/unsafe Git scope must never turn a milestone into a global fact."""
    if branch == "" or not items:
        return items
    from .learning import branch_compatible, branch_stage, safe_branch

    trusted = (("codex", "codex_desktop"), ("hermes", "hermes_local"))
    paired = (api.learning_proof and (channel, api.learning_identity) in trusted
              and safe_branch(branch) and api.token not in branch)
    kept = [part for part in items if not branch_stage(**part)
            or paired and branch_compatible(part["snippet"], branch)]
    if len(kept) < len(items):
        activity.record(api, "branch_uncertain", count=len(items) - len(kept))
    return kept


def _remember(api, channel, session, turn, *, user="", assistant="", workspace="", stop=False,
              started=None, branch="", checkout=None):
    from .learning import analyze, branch_compatible, eligible_turn, extract, extract_assistant, permitted_turn

    if not api.learning or api.startup or not identifier(session) or not identifier(turn):
        return False
    key = tag(api, channel, session, turn)
    session_key = turn_consent.session_tag(api, channel, session)
    if started is None:
        started = time.time()
    permitted = stop or eligible_turn(user)
    if not permitted:
        activity.record(api, "no_candidate" if permitted_turn(user) else "refused")
    items = extract(user, assistant) if permitted and not stop else []
    if branch and permitted and not branch_compatible(user, branch):
        branch = None  # Also prevent an unqualified Stop from adopting the wrong branch.
    items = _scoped(api, channel, branch, items)
    with _transaction(api, create=permitted and not stop) as db:
        if db is None:
            return False
        if not permitted:
            # A revoked or edited turn must not leave a permit for a later Stop.
            _close(db, session_key)
            db.execute("DELETE FROM jobs WHERE turn=?", (key,))
            return False
        if not turn_consent.permitted_tag(api, session_key):
            return False
        now = int(time.time())
        if stop:
            row = db.execute("SELECT room,ts,workspace FROM turns WHERE tag=? AND ts>=?",
                             (key, now - PERMIT_TTL)).fetchone()
            if not row or not row[0] or not row[2] or row[2].partition(".")[0] != tag(api, workspace):
                return False
            started = row[1]
            db.execute("UPDATE turns SET room=0 WHERE tag=?", (key,))
            staged = db.execute("SELECT payload,mac FROM staged WHERE tag=?", (key,)).fetchone()
            db.execute("DELETE FROM staged WHERE tag=?", (key,))
            if not _completed(assistant):
                # An unmatched late Stop cannot revoke a completed job's signed reference.
                db.execute("DELETE FROM context_refs WHERE turn=?", (key,))
                db.execute("UPDATE turns SET workspace=NULL WHERE tag=?", (key,))
                activity.record(api, "interrupted")
                return False
            if staged:
                if not hmac.compare_digest(staged[1], tag(api, api.generation, key, staged[0])):
                    activity.record(api, "storage_error")
                    return False
                items = json.loads(staged[0])
            if checkout:
                branch = checkout()  # Only for a still-authorized, successfully completed turn.
            if row[2] != _where(api, workspace, branch):
                branch = None
                db.execute("DELETE FROM context_refs WHERE turn=?", (key,))
            items = _scoped(api, channel, branch, (items + extract_assistant(assistant))[:row[0]])
            phase = "complete"
        else:
            if not now - PERMIT_TTL <= started <= now + 120:
                return False
            if db.execute("SELECT 1 FROM turns WHERE tag=?", (key,)).fetchone():
                return False
            if channel == "codex" or not _completed(assistant):
                # Only an explicit user save survives an interrupted turn. Any inferred
                # clause must wait for a matching successful Stop, never SessionEnd.
                immediate, deferred = [], []
                for item in items:
                    detail = analyze(item["origin"], item["snippet"])
                    (immediate if detail and detail["op"] == "remember" else deferred).append(item)
                items = immediate
                if channel == "codex":
                    _close(db, session_key)
                    if deferred:
                        if db.execute("SELECT count(*) FROM staged").fetchone()[0] >= MAX_PENDING:
                            activity.record(api, "queue_full")
                            return False
                        raw = json.dumps(deferred, ensure_ascii=False)
                        db.execute("INSERT INTO staged VALUES(?,?,?,?)",
                                   (key, now, raw, tag(api, api.generation, key, raw)))
            room = 3 - len(items) if channel == "codex" else 0
            db.execute("INSERT INTO turns VALUES(?,?,?,?,?)",
                       (key, session_key, _where(api, workspace, branch), room, started))
            phase = "user" if channel == "codex" else "complete"
        queued = _insert(db, api, channel, key, phase, items, started, branch)
        if queued and phase == "complete":
            # A completed job belongs to its turn. SessionEnd (or the next
            # prompt) may run before the detached process has checked consent.
            # Preserve the original MAC and five-minute expiry, never rebind it.
            db.execute("""UPDATE context_refs SET session=?
                WHERE session=? AND turn=? AND state='bound'""",
                (tag(api, "completed", session_key, key), session_key, key))
        due = _due(db)
    if queued:
        activity.record(api, "queued")
    elif not items and (channel == "hermes" or stop and row[0] == 3):
        activity.record(api, "no_candidate")
    if due:
        wake(api)
    return queued


def prompt(api, session, turn, cwd, user, *, started=None, branch=""):
    return _remember(api, "codex", session, turn, user=user, workspace=cwd, started=started, branch=branch)


def stop(api, session, turn, cwd, assistant, *, checkout=None):
    return _remember(api, "codex", session, turn, assistant=assistant, workspace=cwd, stop=True, checkout=checkout)


def hermes(api, session, turn, user, assistant, *, started=None, branch=""):
    return _remember(api, "hermes", session, turn, user=user, assistant=assistant, started=started, branch=branch)


def finish(api, channel, session):
    if not identifier(session):
        return
    with _transaction(api) as db:
        if db is None:
            return
        session_key = turn_consent.session_tag(api, channel, session)
        # SessionEnd carries no prompt. Only a previously authorized, still
        # open Codex turn may wake old work. Hermes checks its live turn itself.
        authorized = channel == "hermes" or db.execute(
            "SELECT 1 FROM turns WHERE session=? AND workspace IS NOT NULL AND ts>=? LIMIT 1",
            (session_key, int(time.time()) - PERMIT_TTL),
        ).fetchone()
        _close(db, session_key)
        _close(db, tag(api, channel, session))
        db.execute("DELETE FROM context_refs WHERE session=?", (session_key,))
        due = authorized and turn_consent.permitted_tag(api, session_key) and _due(db)
    if due:
        wake(api)


def _send(api, payload):
    try:
        reply = api.request("learning", payload, timeout=3)
    except HTTPError as exc:
        exc.close()
        if exc.code in (401, 403):
            return "disabled"
        return "discard" if 400 <= exc.code < 500 and exc.code not in (408, 429) else "retry"
    except (OSError, ValueError, HTTPException):
        return "retry"
    if not isinstance(reply, dict) or type(reply.get("accepted")) is not int:
        return "retry"
    status = reply.get("status")
    if status not in ("queued", "duplicate", "disabled", "ignored"):
        return "retry"
    if "epoch" in reply and status in ("ignored", "queued"):
        epoch = reply["epoch"]
        if epoch is None or (isinstance(epoch, str) and re.fullmatch("[a-f0-9]{32}", epoch)):
            return status, epoch
    return status


def _authorization(api):
    """Check a paired installation without sending the candidate or starting a model."""
    try:
        state = api.request("learning/status", timeout=2)
    except HTTPError as exc:
        exc.close()
        return "disabled" if exc.code in (401, 403) else "retry"
    except (OSError, ValueError, HTTPException):
        return "retry"
    received = time.time()
    if not isinstance(state, dict) or type(state.get("enabled")) is not bool:
        return "retry"
    if (not state["enabled"] or state.get("verified") is not True or state.get("bound") is not True
            or state.get("paused") is not False):
        return "disabled"
    if state.get("policy") not in ("explicit", "review", "balanced"):
        return "retry"
    epoch = state.get("epoch")
    floor = None
    if epoch is not None:
        age = state.get("elapsed_ms")
        if (not isinstance(epoch, str) or not re.fullmatch("[a-f0-9]{32}", epoch)
                or type(age) is not int or not 0 <= age < 10**15):
            return "retry"
        # The response took non-negative time. This gives an upper bound for
        # the grant start on this device, cancelling any constant clock offset.
        floor = received - age / 1000
    return (state.get("channel"), state["policy"], epoch, floor, state.get("context_ref") is True,
            state.get("channel") in ("codex", "hermes") and state.get("branch") is True)


def _paired_payload(payload, started, authorization):
    channel, policy, epoch, floor = authorization[:4]
    if payload["channel"] != channel or not isinstance(started, (int, float)):
        return None
    if epoch is not None:
        if started <= floor or started > time.time() or int(started) != payload["occurred_at"]:
            return None
        payload["epoch"] = epoch
    elif "epoch" in payload:
        return None
    if policy == "explicit":
        if __package__:
            from .learning import analyze
        else:
            from recall.learning import analyze
        payload["items"] = [part for part in payload["items"] if part["origin"] == "user"
                            and (analyze(**part) or {}).get("op") == "remember"]
        if not payload["items"]:
            return None
    return payload


def _branch_payload(api, payload, supported):
    """No retry without a branch for milestones, even after a service downgrade."""
    if __package__:
        from .learning import branch_stage
    else:
        from recall.learning import branch_stage
    plain = [part for part in payload["items"] if not branch_stage(**part)]
    if len(plain) != len(payload["items"]):
        if supported:
            return payload
        if not plain:
            return None
        activity.record(api, "branch_unsupported", count=len(payload["items"]) - len(plain))
    payload.pop("branch")
    payload["items"] = plain
    return payload


def flush(api):
    """Lease one job at a time. The database lock is never held over HTTP."""
    wait = 0
    authorization = None
    refresh = 0
    remaining = 0
    for _ in range(MAX_PENDING):
        with _transaction(api) as db:
            if db is None:
                return 0
            now = int(time.time())
            uid = _due(db)
            if not uid:
                break
            tries, raw, mac, session, started, turn = db.execute("""SELECT j.tries,j.payload,j.mac,t.session,t.ts,j.turn FROM jobs j
                LEFT JOIN turns t ON t.tag=j.turn WHERE j.id=?""", (uid,)).fetchone()
            if not hmac.compare_digest(mac, tag(api, api.generation, raw)):
                db.execute("DELETE FROM jobs WHERE id=?", (uid,))
                activity.record(api, "storage_error")
                continue
            lease = os.urandom(16).hex()
            db.execute("INSERT OR REPLACE INTO dispatch VALUES(1,?,?,?)", (uid, lease, now))
            db.execute("UPDATE jobs SET due=? WHERE id=?", (time.time() + _LEASE, uid))
        if Recall(api.path).generation != api.generation:
            return 0
        payload = json.loads(raw)
        outcome = "discard"
        reason = "session_paused"
        if turn_consent.permitted_tag(api, session):
            if tries:
                activity.record(api, "replayed")
            if api.learning_proof:
                if not remaining or time.monotonic() >= refresh:
                    authorization = _authorization(api)
                    remaining = 4
                    refresh = time.monotonic() + 1
                remaining -= 1
                if isinstance(authorization, str):
                    outcome, payload = authorization, None
                    reason = "disabled" if outcome == "disabled" else "status_retry"
                else:
                    payload = _paired_payload(payload, started, authorization)
                    if not payload:
                        reason = "policy" if authorization[1] == "explicit" else "stale_grant"
                    elif "branch" in payload:
                        payload = _branch_payload(api, payload, authorization[5])
                        if not payload:
                            reason = "branch_unsupported"
                    if payload and authorization[4]:
                        _attach_context(api, session, turn, payload)
            if (payload and turn_consent.permitted_tag(api, session)
                    and Recall(api.path).generation == api.generation):
                outcome = _send(api, payload)
                remaining = 0  # Every subsequent upload needs fresh permission.
                reason = {"queued": "accepted", "duplicate": "duplicate", "ignored": "rejected",
                          "disabled": "disabled", "retry": "disconnected", "discard": "delivery_error"}[
                              outcome[0] if isinstance(outcome, tuple) else outcome]
        with _transaction(api) as db:
            # A crashed worker can be replaced after the lease. Its late
            # response, even a 403, cannot modify the replacement's queue.
            if db is None or not db.execute(
                    "DELETE FROM dispatch WHERE job=? AND lease=?", (uid, lease)).rowcount:
                return 0
            activity.record(api, reason)
            if isinstance(outcome, tuple):
                outcome, epoch = outcome
                if epoch is None:
                    db.execute("DELETE FROM consent")
                else:
                    db.execute("""INSERT INTO consent VALUES(1,?,?) ON CONFLICT(slot)
                        DO UPDATE SET epoch=excluded.epoch,received=excluded.received
                        WHERE consent.epoch<>excluded.epoch""", (epoch, time.time()))
            if outcome == "disabled":
                db.execute("DELETE FROM jobs")
                db.execute("DELETE FROM staged")
                db.execute("DELETE FROM context_refs")
                db.execute("UPDATE turns SET room=0,workspace=NULL")
                return 0
            if outcome != "retry":
                db.execute("DELETE FROM jobs WHERE id=?", (uid,))
                db.execute("DELETE FROM context_refs WHERE turn=? AND state='bound'", (turn,))
            else:
                delay = _DELAYS[min(tries, len(_DELAYS) - 1)]
                # A SessionEnd callback may wake another worker milliseconds later.
                # SQLite retains fractional deadlines even in the existing INTEGER column.
                db.execute("UPDATE jobs SET due=?,tries=tries+1 WHERE id=?", (time.time() + delay, uid))
                if delay <= 120:
                    wait = delay
                # Avoid turning a long offline queue into a burst of failing HTTP calls.
                break
    return wait


def _worker(api):
    """One short recovery window per profile. Never stay resident for the full TTL."""
    import fcntl

    for attempt in range(5):
        seconds = flush(api)
        if not seconds or attempt == 4:
            return
        # A veto, queue rotation or a new turn can wake a different worker while
        # this one is asleep. Only one process may wait on behalf of the profile.
        fd = os.open(_location(api).parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            time.sleep(seconds)
        finally:
            os.close(fd)


if __name__ == "__main__":
    try:
        client = Recall(sys.argv[1])
        _worker(client)
    except Exception:
        # A later worker can recover an expired lease. Do not log host paths or inputs.
        if "client" in globals():
            activity.record(client, "worker_error")
