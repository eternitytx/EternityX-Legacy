"""Isolated UI lab. Real service, private fixtures, loopback model, never a cloud key."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import uvicorn
from agent_tools import ASTRA
from assist import Assistant
from memory import Store, Encoder
from recall import app_for
from test_store import Stub


class Fixture(BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert data["provider"] == "openai-codex" and data["model"] == ASTRA
        body = json.loads(data["messages"][1]["content"])
        assert len(body) == 1 and set(body[0]) == {"source", "title", "body"}
        assert body[0]["title"] == "导出功能核验"
        self.server.checked += 1
        result = dict(
            proposals=[
                dict(
                    title="导出测试进展",
                    body="导出测试已通过，尚无发布证据。",
                    kind="event",
                    evidence=[dict(source=1, quote="导出测试已通过")],
                )
            ]
        )
        time.sleep(0.24)
        payload = json.dumps(
            dict(
                model=ASTRA,
                usage=dict(total_tokens=81),
                choices=[dict(finish_reason="stop", message=dict(content=json.dumps(result)))],
            )
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


def populate(s, theme, mode):
    who = "林川"
    team = "青栎工作室"
    admin_key = s.issue(who, team, "Studio", "studio", True)
    owner = s.auth(admin_key)
    writer = s.auth(s.issue(who, team, "Hermes", "write", True))
    codex = s.auth(s.issue(who, team, "Codex", "write", True))
    with s.db(True) as db:
        db.execute(
            "INSERT INTO prefs VALUES (?,?,?)",
            (who, team, json.dumps(dict(theme=theme, mode=mode, view=0))),
        )
    private = [
        (owner, "每周备份", "周五备份工作资料，并在空目录验证恢复。", "experience"),
        (owner, "上线计划", "周五完成第一轮测试后再安排发布。", "decision"),
        (codex, "工作台设计", "首页展示阶段、证据和阻塞事项。", "fact"),
        (owner, "档案整理规范", "偏好：先给结论再列依据。决定：保留两个布局。", "preference"),
        (codex, "导出功能核验", "导出测试已通过。没有发布证据，周五再确认。", "event"),
    ]
    for actor, title, body, kind in private:
        s.save(actor, dict(title=title, body=body, kind=kind))
    s.save(codex, dict(title="备份习惯", body=private[0][2], status="draft", kind="experience"))
    s.save(
        writer, dict(title="上线计划", body="改到下周一再安排发布。", status="draft", kind="decision")
    )
    return admin_key


def lab(args):
    encoder = Encoder(args.model) if args.model else Stub()
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as fixture:
        fixture.checked = 0
        threading.Thread(target=fixture.serve_forever, daemon=True).start()
        try:
            for case in args.cases.split(","):
                theme, mode, width = case.split("-")
                with tempfile.TemporaryDirectory() as home, socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                    s = Store(home, encoder)
                    key = populate(s, theme, mode)
                    assist = Assistant(
                        f"http://127.0.0.1:{fixture.server_port}/v1/chat/completions", ASTRA, None
                    )
                    with patch.object(
                        Assistant, "config", return_value=None if args.offline else assist
                    ):
                        app = app_for(s, port)
                    server = uvicorn.Server(
                        uvicorn.Config(
                            app, host="127.0.0.1", port=port, access_log=False, log_level="error"
                        )
                    )
                    t = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
                    t.start()
                    try:
                        deadline = time.monotonic() + 8
                        while not server.started:
                            if time.monotonic() > deadline:
                                raise RuntimeError("server not ready")
                            time.sleep(0.02)
                        env = dict(
                            os.environ,
                            AGENT_PORT=str(port),
                            AGENT_CASE=case,
                            AGENT_OUT=str(args.evidence),
                            AGENT_OFFLINE=str(int(args.offline)),
                        )
                        subprocess.run(
                            ["node", str(ROOT / "tests/agent_ui.cjs")],
                            env=env,
                            input=key,
                            text=True,
                            check=True,
                            timeout=95,
                        )
                    finally:
                        server.should_exit = True
                        t.join(6)
        finally:
            fixture.shutdown()
        assert fixture.checked == (0 if args.offline else len(args.cases.split(",")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--cases", default="a-dark-1440,b-light-1440,a-dark-390,b-light-390")
    args = parser.parse_args()
    args.evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
    lab(args)
