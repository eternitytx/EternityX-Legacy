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

from adapters.recall.draft_context import GAP, context_status, private_reviewable, seal, validate
from adapters.recall import learning

KINDS = ("fact", "preference", "decision", "experience", "event", "entity")


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def norm(t):
    return " ".join(unicodedata.normalize("NFKC", t).split())


def candidates(data, *, include_archived=False, support_ids=()):
    """Only offer original private receipts. Listing an ID never authorizes a read."""
    result, seen = {}, set()
    states = ("draft", "archived") if include_archived else ("draft",)
    for v in data["events"].values():
        if not isinstance(v, dict):
            continue
        if v.get("status") not in states and not (
                v.get("status") == "active" and isinstance(v.get("receipt"), dict)
                and isinstance(v["receipt"].get("id"), str) and v["receipt"]["id"] in support_ids):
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
                    wanted[m["id"]] = (t, digest(record[1])[:16], norm(text), text)


_REPLY = re.compile(r"<send_user_message_question_reply>(.*?)</send_user_message_question_reply>", re.S)
_PURPOSE = re.compile(
    r"(?i)仅限|仅供|仅本人|只准|保密|机密|私密|私人|不公开|禁止|勿传|未授权|身份不明|"
    r"不外发|不外传|不共享|不分享|不同步|不转发|不上传|不出端|不要记录|"
    r"(?:团队|项目|部门|工作室|组|空间|专班|事业部|[a-z0-9_-]{2,})\s*(?:内部|专用|专属|限定|可见)|"
    r"(?:仅发给|只发给|仅对|仅向|只对|只供|只允许|只限)[^。!?,;]{1,30}(?:团队|项目|部门|组|空间|成员|人可见|使用|查看|分享|访问)|"
    r"(?:归属|身份|作者|来源)\s*:?\s*(?:尚|暂|仍)?(?:不明|未知|不清|存疑|待核|待确认|未确认|未核)|"
    r"(?:待确认|待核实|待核对|尚未确认)\s*(?:归属|身份|作者|来源)|"
    r"\b(?:private|confidential|only|never|do not|don['’]t)\b"
)
_LABEL = r"(?:密码|密钥|秘钥|口令|令牌|凭据|api[ _-]?key|password|token|secret)"
# Erase a complete isolated assignment only. Never cut a sentence, hide
# corrections, or guess where a multi-part secret ends.
_ASSIGNMENT = re.compile(
    rf"(?i)(^|[。!?;])\s*{_LABEL}\s*[:=]\s*[a-z0-9_./+=@%~-]+\s*(?=[。;]|$)"
)


def _restricted_use(text):
    plain = learning._norm(text)
    compact = re.sub(r"\s+", "", learning._names(plain))
    return any(learning._opted_out(s) or learning._LOCAL_BOUNDARY.search(s)
               or learning._REFUSAL.search(s) or learning._MIXED_REFUSAL.search(s)
               or learning._NO_TRANSFER.search(s) or _PURPOSE.search(s)
               for s in (plain, compact))


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError
    return dict(pairs)


def _reply(raw):
    """Decode only an intact Codex response. Discard all routing metadata."""
    envelope = _REPLY.fullmatch(raw)
    if not envelope:
        return None
    try:
        items = json.loads(envelope[1], object_pairs_hook=_unique)
        if not isinstance(items, list) or len(items) != 1:
            return None
        entry = items[0]
        if (not isinstance(entry, dict) or set(entry) != {"questionItemId", "question", "answer"}
                or not all(isinstance(v, str) and v.strip() for v in entry.values())):
            return None
        key = json.loads(entry["questionItemId"])
        if not (isinstance(key, list) and len(key) == 3 and key[0] == "request_user_input_async"
                and isinstance(key[1], str) and re.fullmatch(r"call_[A-Za-z0-9_-]+", key[1])
                and type(key[2]) is int and key[2] >= 0):
            return None
        question, answer = norm(entry["question"]), norm(entry["answer"])
    except (ValueError, RecursionError):
        return None
    if (_restricted_use(question) or _restricted_use(answer)
            or _restricted_use(question + " " + answer) or not private_reviewable(answer)):
        return None
    if not private_reviewable(question):
        # Never transfer a restricted prompt. An abbreviated choice cannot
        # establish a fact when the question is missing.
        if (not re.search(_LABEL, question, re.I)
                or re.fullmatch(r"(?i)(?:[a-z0-9]+|是|好|好的|对|同意|确认|允许|可以|没错|是的|第?[一二三四五六七八九]+个?)[。!]*", answer)):
            return None
        question = GAP
    return question, answer


def _local_turn(turn, raw):
    """Called only after verifying the complete selected source on this host."""
    text = turn["text"]
    if private_reviewable(text) or GAP in text or _restricted_use(text):
        return turn
    reply = _reply(raw)
    if reply:
        question, answer = reply
        return dict(turn, question=question, text=answer, isolated_hash=digest(text))
    projected = _ASSIGNMENT.sub(lambda m: m[1] + GAP, text)
    if projected != text and private_reviewable(projected):
        return dict(turn, text=projected, isolated_hash=digest(text))
    return turn


def collect(ledger, topics, *, wanted_ids=None, home=None, delegated=False,
            include_archived=False, expected_owner=None, support_only=False):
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
    if support_only and (not include_archived or expected_owner is None or not wanted_ids or len(wanted_ids) > 16):
        raise PermissionError("关联原话需要当前委托和限定清单")
    selected, pending = {}, []
    for uid, v in candidates(data, include_archived=include_archived,
                             support_ids=wanted_ids if support_only else ()).items():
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
            turn = dict(key=s["key"], thread=digest(s["thread"])[:16], at=r[0], text=r[2])
            turns.append(_local_turn(turn, r[3]) if delegated else turn)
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
                            timeout=35 if op == "--wanted" else 60 + 240 * len(batch["proofs"]))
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
    if delegated and reply.get("supports_peers") is True and contexts:
        seeds = [p for p in batch["proofs"] if p["id"] in contexts]
        permission = remote("--wanted", dict(owner=owner, ids=list(contexts), seeds=seeds))
        if permission.get("delegated") is True:
            peers = set(permission.get("peers", []))
            if peers and len(peers) <= 16:
                _, support = collect(ledger, topics, wanted_ids=peers, delegated=True,
                                     include_archived=True, expected_owner=owner, support_only=True)
                batch["support"] = support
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
