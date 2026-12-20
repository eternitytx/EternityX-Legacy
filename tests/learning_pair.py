"""Run exactly one synthetic cross-device turn against a separately managed loopback lab.

The nine cases below run in order. Every invocation uses a new home and thread.
Codex needs codex on PATH. Hermes needs RECALL_HERMES_SOURCE and RECALL_HERMES_PYTHON.
Only the operator of the synthetic service creates, inspects or clears the lab.
"""

import argparse
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import codex_learning_smoke as smoke
import codex_turns as turns
from adapters import Recall
from connect import provision


PLACE = "海蓝服务部署位置"
LANGUAGE = "我的默认语言"
SAVE = "记住：我的默认语言是中文。"
CASES = {
    "codex-write": "我确认海蓝服务部署在甲机。",
    "hermes-prefetch": PLACE,
    "hermes-write": SAVE,
    "codex-prefetch": LANGUAGE,
    "codex-correct": "更正：海蓝服务的部署位置从甲机改为乙机。",
    "hermes-current": PLACE,
    "duplicate": SAVE,
    "privacy": "我确认海蓝服务部署在丙机。token=synthetic-invalid。",
    "offline": "我确认海蓝服务部署在丁机。",
}
READS = {"hermes-prefetch": ("甲机", "乙机"), "codex-prefetch": ("中文", ""),
         "hermes-current": ("乙机", "甲机")}
WRITES = {"codex-write", "hermes-write", "codex-correct", "duplicate"}


def require(ok):
    if not ok:
        raise RuntimeError("Synthetic check failed")


def preflight(folder, channel):
    require(folder.is_absolute())
    directory = folder.lstat()
    require(stat.S_ISDIR(directory.st_mode) and directory.st_uid == os.geteuid() and not directory.st_mode & 0o077)
    path = folder / (channel + ".json")
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 8192)
    api = Recall(path)  # Enforces file owner, permissions and no redirects or environment proxies.
    require(re.fullmatch(r"http://(?:127\.0\.0\.1|localhost):[1-9][0-9]{0,4}", api.url)
            and api.learning and api.learning_proof and api.capture == "off" and not api.startup)
    api.url = api.url.replace("localhost", "127.0.0.1")
    grants = api.capabilities()
    require(grants["member"] == "synthetic-owner" and grants["project"] == "learning-lab"
            and grants["private"] is True and grants["access"] == "write")
    status = api.request("learning/status")
    require(status["channel"] == channel and status["model"] == "rules" and status["policy"] == "balanced"
            and all(status[k] is True for k in ("enabled", "bound", "verified")) and status["paused"] is False)
    return api


class Receiver(turns.Receiver):
    """Observe the actual outbound requests. Only forward the expected synthetic operations."""

    def do_GET(self):
        s = self.server
        try:
            require(self.path == "/v1/learning/status" and s.case in WRITES | {"offline"})
            require(self.headers.get("Authorization") == "Bearer " + s.fixture)
            require(self.headers.get("X-Recall-Learning-Proof") == s.proof)
            require(not int(self.headers.get("Content-Length", 0)))
            s.grants += 1
            if s.case == "offline":
                s.arrived.set()
                require(s.returned.wait(5))
                return self.send_error(503)
            state = s.api.request("learning/status")
            require(state["verified"] and state["enabled"] and state["channel"] == s.channel)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(state).encode())
        except Exception:
            s.failed = True
            self.send_error(400)

    def observe(self, request):
        counts = super().observe(request)
        s = self.server
        if s.case in READS:
            require(len(counts) == 1 and s.context and sum(
                part.get("text", "").count(s.context)
                for item in request["input"] if isinstance(item.get("content"), list)
                for part in item["content"] if isinstance(part, dict)
            ) == 1)
        if s.case in ("privacy", "offline"):
            require(not counts)
        return counts

    def do_POST(self):
        if self.path == "/v1/responses":
            return super().do_POST()
        s = self.server
        try:
            require(self.headers.get("Authorization") == "Bearer " + s.fixture)
            size = int(self.headers["Content-Length"])
            require(0 < size < 8192)
            data = json.loads(self.rfile.read(size))
            proof = self.headers.get("X-Recall-Learning-Proof")
            if self.path == "/v1/context":
                require(not proof and s.case not in ("privacy", "hermes-write", "duplicate", "codex-correct")
                        and data == dict(query=CASES[s.case], limit=4))
                s.reads += 1
                if s.case == "offline":
                    return self.send_error(503)
                reply = s.api.request("context", data)
                s.context = reply["text"]
                if s.case in READS:
                    want, avoid = READS[s.case]
                    require(sum(want in row["content"] for row in reply["items"]) == 1
                            and (not avoid or avoid not in s.context))
            else:
                require(self.path == "/v1/learning" and proof == s.proof and s.case in WRITES
                        and s.grants == 1
                        and data["channel"] == s.channel
                        and data["items"] == [dict(origin="user", snippet=CASES[s.case])])
                s.writes += 1
                reply = s.api.request("learning", data)
                require(reply["status"] == "queued" and reply["accepted"] == 1)
                s.arrived.set()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(reply).encode())
        except Exception:
            s.failed = True
            self.send_error(400)


def copy_profile(root, cwd, server):
    home = root / server.channel
    if server.channel == "codex":
        smoke.prepare(root, cwd, server)
    else:
        source = root / "synthetic.json"
        source.write_text(json.dumps(dict(url=f"http://127.0.0.1:{server.server_port}", token=server.fixture)))
        source.chmod(0o600)
        provision(home, source, "hermes", learning=True, capture="off")
    profile = home / "recall.json"
    settings = json.loads(profile.read_text())
    settings["learning_proof"] = server.proof
    profile.write_text(json.dumps(settings))
    return home


def pending(home):
    path = home / ".recall.json.learning" / "pending.sqlite"
    if not path.exists():
        return (0, 0)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("SELECT count(*),coalesce(max(tries),0) FROM jobs").fetchone()


def until(test):
    end = time.monotonic() + 8
    while not test():
        require(time.monotonic() < end)
        time.sleep(.08)


def snapshot(server):
    language = server.case in ("hermes-write", "duplicate")
    rows = server.api.search(LANGUAGE if language else PLACE, 20)
    return [(row["id"], row["revision"], row["body"]) for row in rows
            if ("默认语言" if language else "海蓝服务") in row["body"]]


def verify_write(server, before):
    case = server.case
    if case == "duplicate":
        # The public API exposes the live revision, not the worker's internal disposition.
        time.sleep(.6)
        require(len(before) == 1 and "中文" in before[0][2] and before == snapshot(server))
        return
    want = {"codex-write": "甲机", "hermes-write": "中文", "codex-correct": "乙机"}[case]

    def changed():
        rows = snapshot(server)
        if len(rows) != 1 or want not in rows[0][2]:
            return False
        if case == "codex-correct":
            return (len(before) == 1 and before[0][0] == rows[0][0] and before[0][1] + 1 == rows[0][1]
                    and "甲机" in before[0][2] and "甲机" not in rows[0][2])
        return not before

    until(changed)


def turn(root, server, result):
    cwd = root / "project"
    cwd.mkdir()
    case = server.case
    home = copy_profile(root, cwd, server)
    before = snapshot(server) if case in WRITES else []
    if case == "duplicate":
        require(len(before) == 1 and "中文" in before[0][2])
    elif case == "codex-correct":
        require(len(before) == 1 and "甲机" in before[0][2])
    else:
        require(not before)
    result["prepared"] = True
    if server.channel == "codex":
        with turns.client(cwd, server, disposable_desktop=True) as send:
            started = time.monotonic()
            hooks = send(CASES[case])
            server.returned.set()
            result.update(turn_ms=round(1000 * (time.monotonic() - started)), hook_ms=hooks[0][1])
            require(len(server.counts) == len(hooks) == 1)
            if case == "offline":
                require(result["turn_ms"] < 2900 and server.arrived.wait(3))
        rows = smoke.recorded(root, "desktop")
        require(not any(r["child"] for r in rows))
    else:
        helper = Path(__file__).with_name("learning_pair_hermes.py").resolve()
        started = time.monotonic()
        proc = subprocess.run([os.environ["RECALL_HERMES_PYTHON"], "-B", str(helper), case],
                              capture_output=True, cwd=cwd, timeout=30)
        require(proc.returncode == 0)
        result["turn_ms"] = round(1000 * (time.monotonic() - started))
    result["host_completed"] = True
    if case in WRITES:
        require(server.arrived.wait(5))
        until(lambda: not pending(home)[0])
        verify_write(server, before)
    elif case == "offline":
        until(lambda: pending(home) == (1, 1))
        result.update(nonblocking=True, retry_pending=True)
    else:
        # Check the durable queue too, even if a detached worker hasn't reached the relay yet.
        require(not pending(home)[0])
    require(not server.failed and server.reads == int(case not in ("codex-correct", "hermes-write", "duplicate", "privacy"))
            and server.grants == int(case in WRITES | {"offline"}) and server.writes == int(case in WRITES))
    result.update(injected=bool(server.counts[0]) if server.channel == "codex" else case in READS,
                  accepted=case in WRITES, status_checks=server.grants, uploads=server.writes, ok=True)


def run(folder, case, result):
    channel = "hermes" if case.startswith("hermes-") else "codex"
    api = preflight(folder, channel)
    result["lab_verified"] = True
    with tempfile.TemporaryDirectory(prefix="recall-synthetic-") as tmp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
        root = Path(tmp).resolve()
        env = dict(PATH=os.environ["PATH"], HOME=str(root), CODEX_HOME=str(root / "codex"),
                   TMPDIR=str(root), LANG="en_US.UTF-8", SHELL="/bin/sh", NO_PROXY="127.0.0.1,localhost",
                   no_proxy="127.0.0.1,localhost", PYTHONDONTWRITEBYTECODE="1")
        if channel == "hermes":
            python, source = (os.environ[key] for key in ("RECALL_HERMES_PYTHON", "RECALL_HERMES_SOURCE"))
            require(Path(python).is_absolute() and Path(source).is_absolute() and ":" not in source)
            env.update(RECALL_HERMES_PYTHON=python, PYTHONPATH=source, HERMES_HOME=str(root / "hermes"))
        server.api, server.case, server.channel = api, case, channel
        server.fixture = os.urandom(24).hex() if case == "offline" else api.token
        server.proof = os.urandom(32).hex() if case == "offline" else api.learning_proof
        server.arrived, server.returned = threading.Event(), threading.Event()
        server.reads = server.writes = server.grants = 0
        server.failed, server.context, server.counts = False, "", []
        thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        try:
            with patch.dict(os.environ, env, clear=True):
                turn(root, server, result)
        finally:
            server.returned.set()
            server.shutdown()
            thread.join(3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profiles", type=Path, required=True)
    parser.add_argument("--case", choices=CASES, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    values = dict(ok=False, lab_verified=False, prepared=False, host_completed=False)
    started = time.monotonic()
    try:
        run(args.profiles, args.case, values)
    except Exception:
        values["ok"] = False  # Never print paths, exceptions, prompts, credentials or server bodies.
    values["elapsed_ms"] = round(1000 * (time.monotonic() - started))
    print(json.dumps(values, sort_keys=True))
    sys.exit(0 if values["ok"] else 1)
