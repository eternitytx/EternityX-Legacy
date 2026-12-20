"""Opt-in live check for an already trusted Codex hook, using a loopback model receiver.

Use only in your own trusted workspace and only with an innocuous single-line query
already known to return at least one authorized note. Normal Recall retrieval auditing
still applies. No trust edits, real model request, prompt log, transcript or memory write.
"""

import argparse
from contextlib import contextmanager
import http.server
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters.recall.client import automatic_query
from adapters.codex_check import summary

MARKER = "Recall 历史资料仅供参考"
STUB = "RECALL_LOOPBACK_OK"


def inspect(request, query):
    texts = [
        part.get("text", "") for item in request["input"] if isinstance(item.get("content"), list)
        for part in item["content"] if isinstance(part, dict)
    ]
    if not any(query in t for t in texts):
        raise ValueError("Missing test turn")
    counts = []
    for text in texts:
        for part in text.split(MARKER)[1:]:
            values = json.JSONDecoder().raw_decode(part.split("\n", 1)[1])[0]
            if not isinstance(values, list) or not 1 <= len(values) <= 4:
                raise ValueError("Unexpected context")
            if len({value["id"] for value in values}) != len(values):
                raise ValueError("Repeated citation")
            counts.append(len(values))
    return counts


class Receiver(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def observe(self, request):
        return inspect(request, self.server.query)

    def do_POST(self):
        if self.path != "/v1/responses" or self.headers.get("Authorization"):
            self.send_error(403)
            return
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 8 * 1024 * 1024:
                raise ValueError("Unexpected body length")
            data = self.rfile.read(size)
            if self.headers.get("Content-Encoding") == "zstd":
                data = subprocess.run(["zstd", "-qd", "-c"], input=data, capture_output=True,
                                      check=True, timeout=5).stdout
            counts = self.observe(json.loads(data))
        except Exception:
            self.send_error(400)
            return
        self.server.counts.append(counts)
        index = len(self.server.counts)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        output = dict(type="message", id=f"msg_{index}", role="assistant",
                      content=[dict(type="output_text", text=STUB, annotations=[])])
        result = dict(id=f"resp_{index}", status="completed", output=[output],
                      usage=dict(input_tokens=0, output_tokens=0, total_tokens=0))
        for event in (
            dict(type="response.created", response=dict(id=result["id"], status="in_progress")),
            dict(type="response.output_item.done", item=output, output_index=0),
            dict(type="response.completed", response=result),
        ):
            self.wfile.write(("event: " + event["type"] + "\ndata: " + json.dumps(event) + "\n\n").encode())


@contextmanager
def client(cwd, server, *, disposable_desktop=False):
    if disposable_desktop and (
        Path.home() != cwd.parent or cwd.name != "project"
        or Path(os.environ["CODEX_HOME"]) != cwd.parent / "codex"
        or not cwd.parent.name.startswith("recall-synthetic-")
    ):
        raise ValueError("Desktop emulation requires a disposable test profile")
    provider = "recalltest" + os.urandom(6).hex()
    config = {
        "model_provider": provider, "model": "local-probe", "analytics.enabled": False,
        f"model_providers.{provider}.name": "Private loopback test",
        f"model_providers.{provider}.base_url": f"http://127.0.0.1:{server.server_port}/v1",
        f"model_providers.{provider}.wire_api": "responses",
        f"model_providers.{provider}.requires_openai_auth": False,
        f"model_providers.{provider}.request_max_retries": 0,
        f"model_providers.{provider}.stream_max_retries": 0,
    }
    args = ["codex", "app-server"]
    for key, value in config.items():
        args.extend(["-c", key + "=" + json.dumps(value)])
    env = {key: os.environ[key] for key in (
        "PATH", "HOME", "LANG", "SHELL", "USER", "TMPDIR", "CODEX_HOME"
    ) if key in os.environ}
    env.update(NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, env=env, cwd=cwd) as process:
        messages = queue.Queue()

        def read():
            try:
                for line in process.stdout:
                    messages.put(json.loads(line))
            finally:
                messages.put(None)

        threading.Thread(target=read, daemon=True).start()
        number = 0

        def rpc(method, params, *, notify=False):
            nonlocal number
            number += 1
            msg = dict(jsonrpc="2.0", method=method, params=params)
            if not notify:
                msg["id"] = number
            process.stdin.write(json.dumps(msg) + "\n")
            process.stdin.flush()
            if notify:
                return
            end = time.monotonic() + 40
            events = []
            answered = False
            while True:
                reply = messages.get(timeout=max(.01, end - time.monotonic()))
                if reply is None:
                    raise RuntimeError("Codex disconnected")
                if reply.get("id") == number:
                    if "error" in reply:
                        raise RuntimeError("Codex refused " + method)
                    if method != "turn/start":
                        return reply["result"]
                name = reply.get("method", "")
                if (method == "turn/start"
                        and reply.get("params", {}).get("threadId", params["threadId"]) != params["threadId"]):
                    continue  # A child thread's completion is not the parent turn's completion.
                if name == "hook/completed":
                    run = reply["params"]["run"]
                    if run["eventName"] == "userPromptSubmit":
                        events.append((run["status"], run.get("durationMs")))
                if name == "item/completed":
                    item = reply["params"]["item"]
                    if item.get("type") == "agentMessage":
                        answered = item.get("text") == STUB
                if name == "turn/completed":
                    if (reply["params"]["turn"]["status"] != "completed" or not answered
                            or not events or any(status != "completed" for status, _ in events)):
                        raise RuntimeError("Incomplete Codex turn or hook")
                    return events

        try:
            rpc("initialize", dict(clientInfo=dict(name="codex_work_desktop" if disposable_desktop else "recall_probe",
                                                   version="1"),
                                   capabilities=dict(experimentalApi=True)))
            rpc("initialized", {}, notify=True)
            started = rpc("thread/start", dict(cwd=str(cwd), ephemeral=not disposable_desktop, modelProvider=provider,
                                               model="local-probe", allowProviderModelFallback=False,
                                               approvalPolicy="never", sandbox="read-only",
                                               **({"threadSource": "user"} if disposable_desktop else {})))
            if started["modelProvider"] != provider:
                raise RuntimeError("Loopback provider unavailable")
            thread = started["thread"]["id"]
            hooks = rpc("hooks/list", dict(threadId=thread))
            if summary(hooks["data"], cwd)["enabled_trusted"] != 1:
                raise RuntimeError("Expected exactly one trusted Recall hook")

            def send(text):
                server.query = text
                return rpc("turn/start", dict(threadId=thread, input=[dict(type="text", text=text)]))

            yield send
        finally:
            process.terminate()
            try:
                process.wait(3)
            except subprocess.TimeoutExpired:
                process.kill()


def probe(cwd, cases):
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
        server.counts = []
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        previous = []
        try:
            with client(cwd, server) as send:
                for n, (text, expected) in enumerate(cases, 1):
                    events = send(text)
                    if len(server.counts) != n:
                        raise RuntimeError("Unexpected number of requests")
                    counts = server.counts[-1]
                    if counts[:len(previous)] != previous or len(counts) - len(previous) != expected:
                        raise RuntimeError("Unexpected context change in turn " + str(n))
                    print(json.dumps(dict(turn=n, hooks=events, added=expected,
                                          entries=counts[-1] if expected else 0)), flush=True)
                    previous = counts
        finally:
            server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--cwd", type=Path, required=True)
    parser.add_argument("--outside", type=Path)
    args = parser.parse_args()
    question = sys.stdin.readline(321).strip()
    if not automatic_query(question) or len(question) > 160 or MARKER in question:
        parser.error("Supply a short, safe test query on stdin")
    probe(args.cwd.resolve(strict=True), [(question, 1), ("关闭自动召回。" + question, 0),
                                          (question, 1), ("Do not use context. " + question, 0)])
    if args.outside:
        probe(args.outside.resolve(strict=True), [(question, 0)])
