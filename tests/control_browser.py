"""Real Studio and local vector model, temporary workspace, injected providers and synthetic input."""

import argparse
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
from agent_browser import populate
from agent_models import Reply, VERSIONS
from memory import Encoder, Store
from recall import app_for
from test_agent_pipeline import PROVIDERS
from test_store import Stub


def infer(provider, model, payload):
    assert provider in PROVIDERS and model == PROVIDERS[provider]
    value = json.loads(payload["text"])
    assert value["question"] == "每周备份"
    assert len(value["sources"]) == 1
    (note,) = value["sources"]
    assert note["title"] == "每周备份"
    body = note["body"]
    proposal = dict(
        title="备份工作资料", body=body, kind="experience", evidence=[dict(source=1, quote=body)]
    )
    return Reply(
        {"proposals": [proposal]},
        dict(input_tokens=360, output_tokens=52, total_tokens=412),
        VERSIONS[provider][-1],
    )


def run(model, out, cases, desk=False):
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    encoder = Encoder(model) if model else Stub()
    for case in cases.split(","):
        theme, mode, width = case.split("-")
        with (
            tempfile.TemporaryDirectory() as home,
            socket.socket() as sock,
            patch("agent_models.complete", side_effect=infer) as call,
        ):
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            s = Store(home, encoder)
            key = populate(s, theme, mode)
            owner = s.auth(key)
            if desk:
                s.issue(owner["user"], owner["project"], "Codex 启动", "read", True)
                s.save(
                    owner,
                    dict(
                        title="服务器配置",
                        body="文档在 https://example.invalid/plan 。",
                        kind="fact",
                    ),
                )
                s.save(
                    owner, dict(title="灰度规则", body="升级前先备份，再验证。", kind="experience")
                )
                s.save(owner, dict(title="原开关", body="星云开关启用。", kind="decision"))
                s.save(owner, dict(title="新开关", body="星云开关禁用。", kind="decision"))
            s.save(
                owner,
                dict(
                    title="导出需求",
                    body="需要导出复核记录。",
                    kind="event",
                    record=dict(
                        topic="交付记录",
                        branch="feature/export",
                        stage="proposed",
                        certainty="reported",
                        evidence="原始提议",
                    ),
                ),
            )
            app = app_for(s, port, agent_providers=PROVIDERS)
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
                env = dict(os.environ, AGENT_PORT=str(port), AGENT_CASE=case, AGENT_OUT=str(out))
                subprocess.run(
                    [
                        "node",
                        str(ROOT / ("tests/desk_live.cjs" if desk else "tests/control_ui.cjs")),
                    ],
                    env=env,
                    input=key,
                    text=True,
                    check=True,
                    timeout=90,
                )
                assert call.call_count == 1
                with s.db() as db:
                    for table in ("agent_plans", "agent_watch", "agent_private"):
                        assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0
            finally:
                server.should_exit = True
                t.join(6)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--model")
    p.add_argument("--desk", action="store_true")
    p.add_argument("--evidence", type=Path, required=True)
    p.add_argument("--cases", default="a-dark-1440,b-light-1440,a-dark-390,b-light-390")
    args = p.parse_args()
    run(args.model, args.evidence, args.cases, args.desk)
