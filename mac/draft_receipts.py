"""Local, read-only attestation of selected user sources. Only verified, bounded user evidence goes to the private operator."""

import hashlib
import json
import re
import sqlite3
import sys
import unicodedata
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

if __name__ == "__main__" and Path(__file__).is_file():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adapters.recall.draft_context import context_status, private_reviewable, seal, validate

KINDS = ("fact", "preference", "decision", "experience", "event", "entity")


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def norm(t):
    return " ".join(unicodedata.normalize("NFKC", t).split())


def candidates(data, *, include_archived=False):
    """Only offer original private receipts. Listing an ID never authorizes a read."""
    result, seen = {}, set()
    states = ("draft", "archived") if include_archived else ("draft",)
    for v in data["events"].values():
        if not isinstance(v, dict) or v.get("status") not in states:
            continue
        receipt, payload = v.get("receipt"), v.get("payload")
        if (not isinstance(receipt, dict) or not isinstance(payload, dict)
                or type(receipt.get("revision")) is not int or receipt["revision"] != 1
                or receipt.get("scope") != "private" or payload.get("kind") not in KINDS
                or not all(isinstance(payload.get(k), str) and payload[k] for k in ("title", "body", "event_id"))
                or not re.fullmatch("codex-daily-[0-9a-f]{64}", payload["event_id"])):
            continue
        uid = receipt.get("id")
        if not isinstance(uid, str) or not uid:
            continue
        if uid in seen:
            result.pop(uid, None)  # Never pick the last of conflicting ledger rows.
            continue
        seen.add(uid)
        result[uid] = v
    return result


def _sources(v):
    rows = v.get("sources")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 64:
        return None
    try:
        for s in rows:
            if (not all(isinstance(s[k], str) and s[k] for k in ("thread", "mid"))
                    or not re.fullmatch("[0-9a-f]{16}", s["project"])
                    or not re.fullmatch("[0-9a-f]{64}", s["hash"])
                    or digest(norm(s["mid"])) != s["key"]
                    or datetime.fromisoformat(s["at"]).tzinfo is None):
                return None
        if len({s["key"] for s in rows}) != len(rows) or len({s["project"] for s in rows}) != 1:
            return None
        return sorted(rows, key=lambda s: datetime.fromisoformat(s["at"]))
    except (KeyError, TypeError, ValueError):
        return None


def _read(db, home, selected):
    for tid, wanted in selected.items():
        record = db.execute(
            """SELECT rollout_path,cwd FROM threads WHERE id=? AND memory_mode!='disabled'
            AND source IN ('vscode','cli','appServer','app_server')""",
            (tid,),
        ).fetchone()
        if not record:
            continue
        path = Path(record[0])
        if not path.is_file():
            path = Path(record[0] + ".zst")
        path = path.resolve()
        if not path.is_file() or not path.is_relative_to(home):
            continue
        reader = open
        if path.suffix == ".zst":
            try:
                from compression import zstd
            except ImportError:
                # A source host without the decoder must retry with a compatible runtime.
                continue
            reader = zstd.open
        with reader(path, "rb") as f:
            for line in f:
                if not line.endswith(b"\n") or not re.search(rb'"role"\s*:\s*"user"', line):
                    continue
                event = json.loads(line)
                m = event.get("payload", {})
                if (
                    event.get("type") != "response_item"
                    or m.get("type") != "message"
                    or m.get("role") != "user"
                    or not m.get("id")
                    or m["id"] not in wanted
                ):
                    continue
                if wanted[m["id"]] is not None:
                    wanted[m["id"]] = False
                    continue
                wanted[m["id"]] = False
                at = datetime.fromisoformat(event["timestamp"])
                if at.tzinfo is None:
                    continue
                t = at.astimezone(UTC).isoformat()
                text = "\n".join(
                    x["text"]
                    for x in m.get("content", [])
                    if x.get("type") == "input_text"
                    and not x["text"]
                    .lstrip()
                    .startswith(
                        (
                            "# AGENTS.md",
                            "<environment_context>",
                            "<permissions instructions>",
                            "<skills_instructions>",
                            "<app-context>",
                        )
                    )
                ).strip()
                if (
                    text
                    and not text.startswith(("<heartbeat>", "<automation", "<turn_aborted>"))
                    and not re.search(
                        r"不要记忆|不要召回|不要记录|不要保存|仅本地|不准调用|不同步|不要同步|不保存|不外传|do not (save|remember)|local only",
                        text,
                        re.IGNORECASE,
                    )
                ):
                    wanted[m["id"]] = (t, digest(record[1])[:16], norm(text))


def collect(ledger, topics, *, wanted_ids=None, home=None, delegated=False,
            include_archived=False, expected_owner=None):
    """Archive input requires the server's exact, currently authorized selection."""
    data = json.loads(ledger.read_text())
    proofs, contexts = [], {}
    batch = {"owner": data["owner"], "proofs": proofs}
    if expected_owner is not None and data["owner"] != expected_owner:
        return batch, contexts
    if wanted_ids is not None and not isinstance(wanted_ids, (list, set, frozenset, tuple)):
        raise ValueError("来源清单格式不正确")
    if include_archived and (delegated is not True or wanted_ids is None):
        raise PermissionError("归档复核需委托授权和明确的来源清单")
    home = (home or Path.home() / ".codex").resolve()
    selected, pending = {}, []
    for uid, v in candidates(data, include_archived=include_archived).items():
        if wanted_ids is not None and uid not in wanted_ids:
            continue
        sources = _sources(v)
        if not sources:
            continue
        pending.append((uid, v["payload"], sources))
        for s in sources:
            selected.setdefault(s["thread"], {})[s["mid"]] = None
    if not selected:
        return batch, contexts
    with closing(sqlite3.connect((home / "state_5.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        _read(db, home, selected)
    for note, p, sources in pending:
        turns = []
        for s in sources:
            r = selected[s["thread"]].get(s["mid"])
            if not r or (r[0], r[1], digest(r[2]), digest(norm(s["mid"]))) != (
                s["at"],
                s["project"],
                s["hash"],
                s["key"],
            ):
                break
            turns.append(dict(key=s["key"], thread=digest(s["thread"])[:16], at=r[0], text=r[2]))
        if len(turns) != len(sources):
            turns = []  # Register a missing-evidence reason without sending a partial group.
        at = max(datetime.fromisoformat(s["at"]) for s in sources).astimezone(timezone(timedelta(hours=8)))
        key = sources[0]["project"]
        topic = topics.get(key, "")
        status = context_status(turns, delegated=delegated)
        if topic and (not isinstance(topic, str) or not re.fullmatch(r"[\w .-]{1,36}", topic)
                      or not private_reviewable(topic)):
            status, topic = "restricted", ""
        elif topic and not delegated and topic not in p["title"] and not (
                topic.endswith("反馈") and "反馈" in p["title"]):
            topic = ""
        proof = {
            "id": note,
            "event": digest(p["event_id"]),
            "digest": digest(json.dumps([p[k] for k in ("kind", "title", "body")], ensure_ascii=False)),
            "sources": digest(json.dumps(sorted((s["key"], s["hash"]) for s in sources))),
            "count": len(sources),
            "workspace": key,
            "topic": topic,
            "supported": status == "verified",
            "evidence": status,
            "context_hash": seal(turns) if status == "verified" else "",
            "at": at.isoformat(),
            "date": at.date().isoformat(),
        }
        if status == "verified":
            if not validate(proof, turns, delegated=delegated):
                continue
            contexts[note] = turns
        proofs.append(proof)
    return batch, contexts


def remote(op, batch):
    import subprocess
    from deploy_config import ssh_host, remote_setup
    if op not in ("--wanted", "--context"):
        raise ValueError("Unsupported operation")
    command = [
        "/usr/bin/ssh", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=8",
        "-T", "-S", "none", ssh_host(),
        remote_setup() + "exec ./runtime/bin/python -EsB ./current/draft_review.py " + op,
    ]
    result = subprocess.run(command, check=True, input=json.dumps(batch).encode(), stdout=subprocess.PIPE,
                            timeout=35 if op == "--wanted" else 60 + 90 * len(batch["proofs"]))
    return json.loads(result.stdout)


def deliver(ledger, topics, *, reassess_ids=None):
    data = json.loads(ledger.read_text())
    owner = data["owner"]
    # Existing daily delivery can recover interrupted, already queued reviews.
    # The server, never a client's "archived" bit, selects eligible originals.
    ids = [uid for uid in candidates(data, include_archived=True)
           if reassess_ids is None or uid in reassess_ids]
    if not ids:
        return 0
    flags = {"reassess": True} if reassess_ids is not None else {}
    reply = remote("--wanted", dict(owner=owner, ids=ids, **flags))
    wanted = set(reply["wanted"]).intersection(ids)
    delegated = reply.get("delegated") is True
    if not wanted or (flags and not delegated):
        return 0
    batch, contexts = collect(ledger, topics, wanted_ids=wanted, delegated=delegated,
                              include_archived=delegated, expected_owner=owner)
    if batch["owner"] != owner or not batch["proofs"]:
        return 0
    return remote("--context", dict(batch, contexts=contexts, **flags))["processed"]


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        raise SystemExit("draft_receipts.py LEDGER TOPICS [--deliver | --reassess]")
    ledger = Path(sys.argv[1])
    topics = json.loads(Path(sys.argv[2]).read_text())
    if sys.argv[3:] == ["--deliver"]:
        print("processed", deliver(ledger, topics))
    elif sys.argv[3:] == ["--reassess"]:
        requested = json.load(sys.stdin)
        if not isinstance(requested, list) or not all(
                isinstance(i, str) and re.fullmatch("[0-9a-f]{32}", i) for i in requested):
            raise SystemExit(2)
        print("processed", deliver(ledger, topics, reassess_ids=set(requested)))
    elif len(sys.argv) == 3:
        # Dry runs never print the user excerpts.
        print(json.dumps(collect(ledger, topics)[0]))
    else:
        raise SystemExit(2)
