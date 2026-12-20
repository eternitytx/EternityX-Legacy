"""Local, read-only attestation of selected user sources. Only verified, bounded user evidence goes to the private operator."""

import hashlib
import json
import re
import sqlite3
import sys
import unicodedata
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

if __name__ == "__main__" and Path(__file__).is_file():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adapters.recall.draft_context import context_status, seal


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def norm(t):
    return " ".join(unicodedata.normalize("NFKC", t).split())


def candidates(data):
    return {v["receipt"]["id"]: v for v in data["events"].values()
            if v["status"] == "draft" and v["receipt"]["revision"] == 1
            and v["receipt"]["scope"] == "private"}


def collect(ledger, topics, *, wanted_ids=None, home=None, delegated=False):
    data = json.loads(ledger.read_text())
    pending = candidates(data)
    if wanted_ids is not None:
        pending = {k: v for k, v in pending.items() if k in wanted_ids}
    home = home or Path.home() / ".codex"
    db = sqlite3.connect((home / "state_5.sqlite").as_uri() + "?mode=ro", uri=True)
    selected = {}
    for v in pending.values():
        for s in v["sources"]:
            selected.setdefault(s["thread"], {})[s["mid"]] = None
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
        if not path.is_file() or not path.resolve().is_relative_to(home):
            continue
        reader = open
        if path.suffix == ".zst":
            from compression import zstd
            reader = zstd.open
        with reader(path, "rb") as f:
            for line in f:
                if b'"role":"user"' not in line[:400].replace(b" ", b"") or not line.endswith(b"\n"):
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
                t = datetime.fromisoformat(event["timestamp"]).astimezone(UTC).isoformat()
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
                if wanted[m["id"]] is not None:
                    wanted[m["id"]] = False
                elif (
                    text
                    and not text.startswith(("<heartbeat>", "<automation", "<turn_aborted>"))
                    and not re.search(
                        r"不要记忆|不要召回|不要记录|不要保存|仅本地|不准调用|不同步|不要同步|不保存|不外传|do not (save|remember)|local only",
                        text,
                        re.IGNORECASE,
                    )
                ):
                    wanted[m["id"]] = (t, digest(record[1])[:16], norm(text))
    db.close()
    proofs = []
    contexts = {}
    for v in pending.values():
        sources = v["sources"]
        p = v["payload"]
        if (
            not re.fullmatch("codex-daily-[0-9a-f]{64}", p["event_id"])
            or p["kind"] != "decision"
            or not sources
            or len({s["key"] for s in sources}) != len(sources)
            or len({s["project"] for s in sources}) != 1
        ):
            continue
        turns = []
        for s in sorted(sources, key=lambda src: datetime.fromisoformat(src["at"])):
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
        if topic and topic not in p["title"] and not (topic.endswith("反馈") and "反馈" in p["title"]):
            topic = ""
        note = v["receipt"]["id"]
        status = context_status(turns, delegated=delegated)
        if status == "verified":
            contexts[note] = turns
        proofs.append(
            {
                "id": v["receipt"]["id"],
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
        )
    return {"owner": data["owner"], "proofs": proofs}, contexts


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


def deliver(ledger, topics):
    data = json.loads(ledger.read_text())
    owner, ids = data["owner"], list(candidates(data))
    if not ids:
        return 0
    reply = remote("--wanted", dict(owner=owner, ids=ids))
    wanted = set(reply["wanted"]).intersection(ids)
    if not wanted:
        return 0
    batch, contexts = collect(ledger, topics, wanted_ids=wanted, delegated=reply.get("delegated") is True)
    if batch["owner"] != owner or not batch["proofs"]:
        return 0
    return remote("--context", dict(batch, contexts=contexts))["processed"]


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        raise SystemExit("draft_receipts.py LEDGER TOPICS [--deliver]")
    ledger = Path(sys.argv[1])
    topics = json.loads(Path(sys.argv[2]).read_text())
    if sys.argv[3:] == ["--deliver"]:
        print("processed", deliver(ledger, topics))
    elif len(sys.argv) == 3:
        # Dry runs never print the user excerpts.
        print(json.dumps(collect(ledger, topics)[0]))
    else:
        raise SystemExit(2)
