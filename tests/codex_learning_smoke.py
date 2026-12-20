"""Run a real Codex parent/child lifecycle with a disposable profile and loopback services.

No path, credential, executable hook or prompt is accepted from the caller. The only
trusted command is the locally generated observer wrapping this checkout's hook in a
new temporary home. The real CLI still performs its normal trust checks.
"""

import argparse
import asyncio
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import codex_turns as turns
from adapters.codex_check import check
from adapters.recall.client import _START_NOTICE
from connect import provision


DECISION = "项目已决定使用蓝杉方案。"
EVIDENCE = "蓝杉项目的回归测试已通过。"
CHILD = "记住：蓝杉子任务已验收。"
ROOT = Path(__file__).resolve().parents[1]
KEYS = {"userPromptSubmit": "user_prompt_submit", "stop": "stop", "sessionEnd": "session_end"}

# Save only test event metadata. No prompt, answer, transcript, raw identifier or key.
OBSERVER = r'''
import hashlib, json, os, sqlite3, subprocess, sys
from pathlib import Path
from contextlib import closing
raw = sys.stdin.buffer.read(65537)
event = json.loads(raw)
root = Path(__file__).resolve().parent
def key(field):
    return hashlib.sha256(event.get(field, "").encode()).hexdigest()
entry = dict(event=event["hook_event_name"], child=bool(event.get("agent_id")),
             active=event.get("stop_hook_active"), session=key("session_id"), turn=key("turn_id"))
state = root / "codex" / "state_5.sqlite"
with closing(sqlite3.connect(state.as_uri()+"?mode=ro", uri=True, timeout=.1)) as db:
    row = db.execute("SELECT source,thread_source,agent_path,attached_thread_parent_id,originator "
                     "FROM threads WHERE id=? LIMIT 1", (event["session_id"],)).fetchone()
entry["identity"] = ("missing" if not row else "desktop"
                     if row == ("vscode", "user", None, None, "codex_work_desktop")
                     else "exec" if row[0] == "exec" else "other")
with (root / "events.jsonl").open("a") as records:
    records.write(json.dumps(entry)+"\n")
subprocess.run([sys.executable, "-I", "-B", "-S", *sys.argv[1:]], input=raw, check=True)
'''


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


class Receiver(turns.Receiver):
    def do_POST(self):
        size = int(self.headers["Content-Length"])
        if not 0 < size <= 8 * 1024 * 1024:
            return self.send_error(400)
        data = self.rfile.read(size)
        if self.path == "/v1/responses" and not self.headers.get("Authorization"):
            if self.headers.get("Content-Encoding") == "zstd":
                data = subprocess.run(["zstd", "-qd", "-c"], input=data, capture_output=True,
                                      check=True, timeout=5).stdout
            return self.respond(json.loads(data))
        if self.headers.get("Authorization") != "Bearer " + self.server.fixture:
            return self.send_error(403)
        p = json.loads(data)
        if self.path == "/v1/context":
            self.server.queries.append(p["query"])
            items = [dict(id="a" * 32)]
            reply = dict(text=_START_NOTICE + json.dumps(items), items=items)
        elif self.path == "/v1/learning":
            self.server.posts.append((self.server.parent_answer.is_set(), p))
            self.server.started.set()
            if len(self.server.posts) == 1:
                if not self.server.release.wait(6):
                    self.server.blocked = True
                return self.send_error(503)
            reply = dict(status="queued", accepted=len(p["items"]))
            self.server.retried.set()
        else:
            return self.send_error(404)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(reply).encode())

    def respond(self, body):
        child = any(
            CHILD in part.get("text", "")
            for item in body["input"] if item.get("role") == "user"
            for part in item.get("content", []) if isinstance(part, dict)
        )
        desktop = self.server.case == "desktop"
        if child:
            self.server.child.set()
        else:
            self.server.contexts.append((self.server.case, turns.inspect(body, DECISION)))
        if desktop and not self.server.requested and not child:
            namespaces = [t for t in body["tools"] if t.get("type") == "namespace"
                          and any(f.get("name") == "spawn_agent" for f in t.get("tools", []))]
            require(len(namespaces) == 1, "No unique Codex spawn_agent namespace")
            self.server.requested = True
            output = dict(type="function_call", name="spawn_agent", namespace=namespaces[0]["name"],
                          id="fc_probe", call_id="call_probe",
                          arguments=json.dumps(dict(message=CHILD, fork_context=False)))
        else:
            if desktop and not child:
                require(self.server.child.wait(6), "Child model request missing")
                self.server.parent_answer.set()
            output = dict(type="message", id="msg_" + os.urandom(6).hex(), role="assistant",
                          content=[dict(type="output_text", text=EVIDENCE, annotations=[])])
        result = dict(id="resp_" + os.urandom(6).hex(), status="completed", output=[output],
                      usage=dict(input_tokens=0, output_tokens=0, total_tokens=0))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in (
            dict(type="response.created", response=dict(id=result["id"], status="in_progress")),
            dict(type="response.output_item.done", item=output, output_index=0),
            dict(type="response.completed", response=result),
        ):
            self.wfile.write(("event: " + event["type"] + "\ndata: " + json.dumps(event) + "\n\n").encode())


def prepare(root, cwd, server):
    source = root / "synthetic.json"
    url = f"http://127.0.0.1:{server.server_port}"
    source.write_text(json.dumps(dict(url=url, token=server.fixture)))
    source.chmod(0o600)
    home = provision(root / "codex", source, "codex", cwd, capture="off",
                     learning=True, learning_identity="codex_desktop")
    observer = root / "observe.py"
    observer.write_text(OBSERVER)
    hooks = home / "hooks.json"
    data = json.loads(hooks.read_text())
    prefix = [sys.executable, "-I", "-B", "-S"]
    args = [str(ROOT / "adapters/codex_hook.py"), str(home / "recall.json")]
    command = shlex.join([*prefix, str(observer), *args])
    require(set(data["hooks"]) == {"UserPromptSubmit", "Stop", "SessionEnd"}, "Unexpected generated event")
    for groups in data["hooks"].values():
        (group,) = groups
        (hook,) = group["hooks"]
        require(shlex.split(hook["command"]) == prefix + args, "Unexpected generated hook")
        hook["command"] = command
    hooks.write_text(json.dumps(data))
    config = home / "config.toml"
    config.write_text(
        'model_provider="localtest"\nmodel="local-probe"\n[analytics]\nenabled=false\n'
        '[model_providers.localtest]\nname="Synthetic Recall"\nbase_url="' + url + '/v1"\n'
        'wire_api="responses"\nrequires_openai_auth=false\nrequest_max_retries=0\nstream_max_retries=0\n'
    )

    def metadata(expected):
        with patch("adapters.codex_check.summary", side_effect=lambda rows, *_: rows):
            (entry,) = asyncio.run(check(cwd))
        require(not entry.get("errors") and not entry.get("warnings"), "Host config error")
        rules = entry["hooks"]
        require(len(rules) == 3 and {r["eventName"] for r in rules} == set(KEYS), "Unexpected hook set")
        for rule in rules:
            require(
                rule["command"] == command and rule["sourcePath"] == str(hooks)
                and rule["key"] == f"{hooks}:{KEYS[rule['eventName']]}:0:0"
                and rule["enabled"] and not rule["isManaged"] and rule["trustStatus"] == expected
                and rule["source"] == "user" and rule["handlerType"] == "command"
                and re.fullmatch("sha256:[a-f0-9]{64}", rule["currentHash"]),
                "Refusing unexpected source or command",
            )
        return rules

    # Trust exactly the host hashes for the one generated command in this new test home.
    rules = metadata("untrusted")
    with config.open("a") as output:
        for rule in rules:
            output.write('[hooks.state.' + json.dumps(rule["key"]) + ']\ntrusted_hash='
                         + json.dumps(rule["currentHash"]) + '\n')
    metadata("trusted")


def recorded(root, expected):
    path = root / "events.jsonl"
    deadline = time.monotonic() + 3
    while True:
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        if any(row["event"] == "SessionEnd" for row in rows) or time.monotonic() > deadline:
            break
        time.sleep(.03)
    require(rows, "No hook results")
    path.unlink()
    require(all(r["identity"] == expected for r in rows), "Wrong session metadata at hook time")
    main = [r for r in rows if not r["child"]]
    names = [r["event"] for r in main]
    require(len(names) >= 3 and names[0] == "UserPromptSubmit" and names[-1] == "SessionEnd"
            and set(names[1:-1]) == {"Stop"}, "Unexpected root events: " + str(names))
    require(all(r["session"] == main[0]["session"] for r in main)
            and all(r["turn"] == main[0]["turn"] and r["active"] is False for r in main[1:-1]),
            "Unmatched Stop")
    return rows


def run(root, server):
    cwd = root / "project"
    cwd.mkdir()
    server.fixture = os.urandom(20).hex()
    server.posts, server.queries, server.contexts = [], [], []
    server.started, server.retried, server.child = threading.Event(), threading.Event(), threading.Event()
    server.parent_answer = threading.Event()
    server.blocked = server.requested = False
    prepare(root, cwd, server)

    server.case = "desktop"
    with patch.object(turns, "STUB", EVIDENCE), turns.client(cwd, server, disposable_desktop=True) as send:
        send(DECISION)
        require(server.started.wait(3) and not server.blocked, "Hook waited for delivery")
        server.release.set()
        require(server.retried.wait(6), "Detached retry missing")
    rows = recorded(root, "desktop")
    (child,) = [r for r in rows if r["child"]]
    require(child["event"] == "UserPromptSubmit" and child["session"] == rows[0]["session"]
            and child["turn"] != rows[0]["turn"], "Missing real child prompt")
    require(server.queries == [DECISION], "Child query leaked")
    for ephemeral in (False, True):
        server.case = "missing" if ephemeral else "exec"
        argv = ["codex", "exec", "--json", "--skip-git-repo-check", "--sandbox", "read-only"]
        if ephemeral:
            argv.append("--ephemeral")
        result = subprocess.run([*argv, DECISION], cwd=cwd, text=True, capture_output=True, timeout=30)
        require(result.returncode == 0 and EVIDENCE in result.stdout, "Local Codex exec failed")
        recorded(root, server.case)
    time.sleep(.25)  # Allow any erroneously detached child to reach the loopback receiver.
    require(server.queries == [DECISION, DECISION], "Wrong retrieval boundary")
    require(("exec", []) in server.contexts and ("missing", [1]) in server.contexts
            and ("desktop", [1]) in server.contexts, "Wrong model context")
    require(len(server.posts) == 2 and all(completed for completed, _ in server.posts), "Unexpected early write")
    first, second = [p for _, p in server.posts]
    require(first == second and first["channel"] == "codex"
            and first["items"] == [dict(origin="user", snippet=DECISION), dict(origin="assistant", snippet=EVIDENCE)],
            "Unexpected delivery content or duplicate")
    return dict(desktop="verified", child="skipped", exec="skipped", ephemeral="read_only",
                stops=sum(row["event"] == "Stop" for row in rows),
                same_turn=True, stop_hook_active=False, retry_same_event=True, batches=1)


def probe():
    with tempfile.TemporaryDirectory(prefix="recall-synthetic-") as tmp, \
            ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
        root = Path(tmp).resolve()
        env = dict(PATH=os.environ["PATH"], HOME=str(root), CODEX_HOME=str(root / "codex"),
                   TMPDIR=str(root), LANG="en_US.UTF-8", SHELL="/bin/sh", NO_PROXY="127.0.0.1,localhost",
                   no_proxy="127.0.0.1,localhost")
        server.release = threading.Event()
        thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        try:
            with patch.dict(os.environ, env, clear=True):
                return run(root, server)
        finally:
            server.release.set()
            server.shutdown()
            thread.join(3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", action="store_true", required=True)
    parser.parse_args()
    print(json.dumps(probe(), sort_keys=True))
