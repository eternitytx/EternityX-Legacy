"""Opt-in Codex hooks. Stop sees only the current final reply, never a transcript."""

import hmac
import json
import os
import re
import signal
import sqlite3
import stat
import sys
import time
from contextlib import closing
from http.client import HTTPException
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import Recall
from adapters.recall import activity, checkout, delivery, turn_consent
from adapters.recall.checkout import _head
from adapters.recall.client import automatic_query, safe_turn


def workspace(path):
    directory = Path(path).resolve(strict=True)
    home = Path.home().resolve()
    if not directory.is_dir() or directory == Path(directory.anchor) or home.is_relative_to(directory):
        raise ValueError("请限定到项目目录")
    return directory


def in_scope(client, cwd):
    """Multi-root profiles prohibit legacy capture. Learning has a separate explicit switch."""
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return False
    if client.cwds is not None:
        if client.cwd is not None or client.capture != "off" or not isinstance(client.cwds, list):
            return False
        roots = client.cwds
    else:
        roots = [client.cwd]
    if not roots or any(not isinstance(p, str) or not Path(p).is_absolute() for p in roots):
        return False
    try:
        current = Path(cwd).resolve(strict=True)
        # The provisioner stored canonical roots. Do not silently follow a
        # later replacement symlink to another repository.
        if any(Path(p).is_symlink() for p in roots):
            return False
        approved = [workspace(p) for p in roots]
        if client.learning and any(str(path) != original for path, original in zip(approved, roots)):
            return False
    except (ValueError, OSError, RuntimeError):
        return False
    return current.is_dir() and any(current.is_relative_to(root) for root in approved)


def _checkout(client, cwd):
    return checkout.read(client, cwd, _head)


def _first_request(client, session, turn, *, startup=False):
    # Codex runs duplicate hook definitions concurrently. Only cache an opaque,
    # short-lived turn tag inside the same private profile. No transcript or query.
    if not session or not turn:
        return True
    path = client.path.with_suffix(".starts.sqlite" if startup else ".turns.sqlite")
    parent = path.parent.stat()
    if parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
        return False
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_uid != os.geteuid() or s.st_mode & 0o077:
            return False
    finally:
        os.close(fd)
    tag = hmac.digest(client.scope.encode(), (session + "\0" + turn).encode(), "sha256")
    now = int(time.time())
    with closing(sqlite3.connect(path, timeout=0.15)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS seen(tag BLOB PRIMARY KEY, at INTEGER)")
        db.execute("DELETE FROM seen WHERE at < ? OR at > ?", (now - 120, now + 120))
        return db.execute("INSERT OR IGNORE INTO seen VALUES(?,?)", (tag, now)).rowcount == 1


def _startup(payload, config):
    session = payload.get("session_id")
    if (
        payload.get("source") != "startup"
        or payload.get("role", "user") != "user"
        or any(payload.get(k, False) is not False for k in ("is_bot", "is_subagent"))
        or any(payload.get(k) is not None for k in (
            "agent_id", "agent_type", "parent_session_id", "parent_thread_id", "prompt", "turn_id",
        ))
        or not isinstance(session, str)
        or not re.fullmatch(r"[a-f0-9]{8}-[a-f0-9]{4}-[47][a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}", session)
    ):
        return {}
    client = Recall(config)
    if (
        not client.startup or client.learning or client.capture != "off" or client.queue_enabled
        or client.cwds is not None or not in_scope(client, payload.get("cwd"))
        or str(workspace(client.cwd)) != client.cwd
        or not _first_request(client, session, "startup", startup=True)
    ):
        return {}
    context = client.startup_context()
    if not context:
        return {}
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}


def _identity(client, session):
    """Metadata only. A missing row can preserve retrieval, never authorize new learning."""
    if client.learning_identity is None and client.codex_home is None:
        return "profile", None
    if client.learning_identity != "codex_desktop" or not isinstance(client.codex_home, str):
        return "denied", "profile_mismatch"
    root = Path(client.codex_home)
    runtime = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        if (not root.is_absolute() or not runtime.is_absolute() or root != runtime.resolve(strict=True)
                or root.is_symlink() or root.stat().st_uid != os.geteuid() or root.stat().st_mode & 0o022):
            return "denied", "profile_mismatch"
        if not session:
            return "read", "missing_session"
        path = root / "state_5.sqlite"
        current = path.lstat()
        if not stat.S_ISREG(current.st_mode) or current.st_uid != os.geteuid() or current.st_mode & 0o022:
            return "denied", "metadata_unsafe"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.08)) as db:
            db.execute("PRAGMA query_only=ON")
            row = db.execute(
                "SELECT source,thread_source,agent_path,attached_thread_parent_id,originator "
                "FROM threads WHERE id=? LIMIT 1", (session,)
            ).fetchone()
    except FileNotFoundError:
        return "read", "metadata_absent"
    except sqlite3.OperationalError as exc:
        busy = getattr(exc, "sqlite_errorcode", None) in (5, 6)
        return "read", "metadata_busy" if busy else "metadata_query"
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        return "read", "metadata_unavailable"
    if not row:
        return "read", "metadata_no_row"
    source, kind, agent, parent, origin = row
    if agent is not None or parent is not None:
        return "denied", "metadata_child"
    if source != "vscode":
        return "denied", "metadata_source"
    if kind not in (None, "user") or origin not in (None, "Codex Desktop", "codex_work_desktop"):
        return "denied", "metadata_rejected"
    if not kind or not origin:
        return "read", "metadata_incomplete"
    return "desktop", None


def identity(client, session):
    return _identity(client, session)[0]


def _learn(client, payload, event, session, turn, started, *, desktop=False, branch=""):
    """All network delivery is detached. A failure must never continue a stopped turn."""
    if not client.learning:
        delivery.discard_disabled(client)
        return True
    if client.startup:
        return False
    if event == "SessionEnd":
        if payload.get("reason") == "other":
            delivery.finish(client, "codex", session)
        return False
    cwd = str(Path(payload["cwd"]).resolve(strict=True))
    if event == "Stop":
        answer = payload.get("last_assistant_message") if payload.get("stop_hook_active") is False else None
        delivery.stop(client, session, turn, cwd, answer,
                      checkout=(lambda: _checkout(client, cwd)) if desktop else None)
        return False
    from adapters.recall.learning import permitted_turn

    query = payload.get("prompt")
    allowed = permitted_turn(query)
    try:
        delivery.prompt(client, session, turn, cwd, query, started=started, branch=branch)
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        activity.record(client, "storage_error")  # Still allow a safe context read.
    return allowed


def run(payload, config):
    started = time.time()
    if isinstance(payload, dict) and payload.get("hook_event_name") == "SessionStart":
        try:
            return _startup(payload, config)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, HTTPException, sqlite3.Error):
            return {}
    event = payload.get("hook_event_name") if isinstance(payload, dict) else None
    if event not in ("UserPromptSubmit", "Stop", "SessionEnd"):
        return {}
    client = Recall(config)
    session, turn = payload.get("session_id", ""), payload.get("turn_id", "")
    observed = {"UserPromptSubmit": ("started",), "Stop": ("finished",), "SessionEnd": ("ended",)}[event]
    # The private kit probes retrieval with no conversation or turn. It must
    # neither manufacture activity nor create state that outlives a rollback.
    probe = event == "UserPromptSubmit" and not session and not turn

    def reject(reason):
        if not probe:
            activity.record(client, *observed, reason)
        delivery.forget_context(client, "codex", session)
        return {}

    if (
        any(payload.get(k) for k in ("agent_id", "agent_type", "parent_session_id", "parent_thread_id",
                                         "is_bot", "is_subagent", "is_group", "is_cron", "is_api",
                                         "group_id", "author_id", "chat_type", "is_automation", "is_background"))
        or any(payload.get(k) in ("api", "api_server", "cron", "subagent", "webhook", "automation", "worker")
               for k in ("platform", "source"))
        or payload.get("role", "user") != "user"
    ):
        return reject("restricted")
    if any(not isinstance(v, str) or len(v) > 256 or not v.isprintable() for v in (session, turn)):
        return reject("invalid_identifier")
    if not in_scope(client, payload.get("cwd")):
        return reject("outside_scope")
    access, reason = _identity(client, session)
    if access == "denied":
        return reject(reason)
    if not delivery.identifier(session):
        reason = "missing_session"
    elif event != "SessionEnd" and not delivery.identifier(turn):
        reason = "missing_turn"
    if reason:
        access = "read"
        if not probe:
            activity.record(client, *observed, reason)
        delivery.forget_context(client, "codex", session)
    else:
        activity.record(client, *observed)
    ticket, branch, cwd = None, "", None
    try:
        if session:
            # Missing desktop metadata may restrict a session, never lift a veto.
            text = payload.get("prompt") if event == "UserPromptSubmit" else None
            if not turn_consent.allowed(client, "codex", session, text, verified=access != "read"):
                activity.record(client, "session_paused")
                delivery.cancel_session(client, "codex", session)
                return {}
            if (event == "UserPromptSubmit" and access == "desktop" and client.learning
                    and delivery.identifier(turn)):
                from adapters.recall.learning import permitted_turn

                cwd = str(Path(payload["cwd"]).resolve(strict=True))
                branch = _checkout(client, cwd) if permitted_turn(text) else None
                if client.learning_proof:
                    scope = delivery.tag(client, "checkout", cwd, branch) if branch else cwd
                    ticket = delivery.begin_context(client, "codex", session, turn,
                                                    scope if branch is not None else "", text)
            elif event == "SessionEnd":
                delivery.forget_context(client, "codex", session)
        if access == "read":
            if event != "UserPromptSubmit":
                return {}
            from adapters.recall.learning import permitted_turn
            permitted = permitted_turn(payload.get("prompt"))
        else:
            permitted = _learn(client, payload, event, session, turn, started,
                               desktop=access == "desktop", branch=branch)
    except (ImportError, OSError, ValueError, RuntimeError, TypeError, sqlite3.Error):
        activity.record(client, "storage_error")
        permitted = not client.learning
    query = payload.get("prompt")
    if event != "UserPromptSubmit" or not permitted or not safe_turn(query, 820):
        return {}
    if access != "read" and not client.learning and client.capture != "off":
        saved = client.submit(query, session, turn)
        if saved:
            if saved.get("status") == "queued":
                return {"systemMessage": "保存在本机待发送队列，尚未写入 Recall。"}
            if saved.get("status") != "active":
                return {"systemMessage": "已加入 Recall 待确认"}
            text = "已写入项目共享库" if saved.get("scope") == "shared" else "已保存到 Recall 个人空间"
            return {"systemMessage": text}
    if not automatic_query(query):
        return {}
    try:
        if not _first_request(client, session, turn):
            return {}
        receipt = {}
        link = ("codex", session, turn) if access == "desktop" and client.learning_proof and cwd else None
        context, _ = client.automatic_context(query, receipt=receipt, branch=branch, turn=link)
        current = identity(client, session) if client.learning else access
        if (client.learning and (Recall(client.path).generation != client.generation
                or current == "denied"
                or session and not turn_consent.allowed(client, "codex", session))):
            return {}
        if client.learning and access != "read" and session and turn:
            delivery.after_query(client, query)
        if context and cwd and branch is not None and (
                current != "desktop" or _checkout(client, cwd) != branch):
            return {}
    except (OSError, ValueError, HTTPException, sqlite3.Error):
        return {}
    if not context:
        return {}
    if current == "desktop":
        delivery.injected(client, ticket, receipt)
    return {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": context,
        }
    }


def _deadline(*_):
    raise TimeoutError()


if __name__ == "__main__":
    startup = sys.argv[2:] == ["--startup"]
    quiet = startup
    try:
        if hasattr(signal, "setitimer"):
            signal.signal(signal.SIGALRM, _deadline)
            signal.setitimer(signal.ITIMER_REAL, 3.5)
        line = sys.stdin.buffer.read(65537)
        payload = json.loads(line) if len(line) <= 65536 else {}
        event = payload.get("hook_event_name") if isinstance(payload, dict) else None
        if event == "UserPromptSubmit" and hasattr(signal, "setitimer"):
            signal.setitimer(signal.ITIMER_REAL, 5.7)
        quiet = startup or event in ("Stop", "SessionEnd")
        valid = event == "SessionStart" if startup else event in ("UserPromptSubmit", "Stop", "SessionEnd")
        result = run(payload, sys.argv[1]) if valid else {}
    except Exception:
        result = {} if quiet else {"systemMessage": "Recall 本轮请求未完成，请检查连接、权限或敏感内容。"}
    print(json.dumps(result, ensure_ascii=False))
