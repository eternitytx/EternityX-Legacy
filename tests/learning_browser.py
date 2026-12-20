"""Run the desktop review workflow against a temporary app and real local worker."""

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

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_models import CallError, Reply, VERSIONS
from memory import Store
from recall import app_for
from test_agent_pipeline import PROVIDERS
from test_store import Stub


class RecoverableEncoder(Stub):
    attempts = 0

    def encode(self, text):
        if "潮汐项目" in text and self.attempts < 3:
            self.attempts += 1
            raise RuntimeError("internal implementation detail")
        return super().encode(text)


def infer(provider, model, request):
    assert provider == "flash" and model is PROVIDERS["flash"]
    payload = json.loads(request["text"])
    assert set(payload) == {"candidate"}
    value = payload["candidate"]
    if value == "岩泉项目的回归测试已通过。":
        raise CallError()
    assert value == "蓝杉项目的回归测试已通过。"
    return Reply(
        {"useful": True, "quote": "回归测试已通过"},
        {"input_tokens": 97, "output_tokens": 27, "total_tokens": 124},
        VERSIONS["flash"][-1],
    )


def run():
    with (
        tempfile.TemporaryDirectory() as lab,
        socket.socket() as sock,
        patch("agent_models.runtime", return_value=({"flash": PROVIDERS["flash"]}, "April")),
        patch("agent_models.complete", side_effect=infer) as model,
    ):
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        store = Store(lab, RecoverableEncoder())
        spaces = [("April", "Pine"), ("April", "Lake"), ("March", "Pine")]
        keys = [store.issue(user, project, "Studio", "studio", True) for user, project in spaces]
        writer = store.issue("April", "Pine", "Sample Writer", "write", True)
        store.issue("April", "Pine", "Reader", "read", True)
        store.issue("March", "Pine", "Neighbor", "write", True)
        shared = store.issue("April", "Pine", "Shared Studio", "studio", False)
        app = app_for(store, port)
        server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=port, access_log=False, log_level="error",
        ))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(300):
                if server.started:
                    break
                time.sleep(.03)
            assert server.started
            subprocess.run(
                ["node", str(Path(__file__).with_name("learning_live.cjs"))],
                input=json.dumps([port, keys, writer, shared]), text=True, check=True, timeout=100,
            )
            assert model.call_count == 2
            assert store.encoder.attempts == 3
            with store.db() as db:
                active = db.execute("SELECT owner,project,body FROM notes WHERE status='active'").fetchall()
                assert len(active) == 4
                assert {(r["owner"], r["project"]) for r in active} == {("April", "Pine")}
                assert any("乙机" in r["body"] for r in active)
        finally:
            server.should_exit = True
            thread.join(8)


if __name__ == "__main__":
    for key in list(os.environ):
        if key.startswith("RECALL_"):
            del os.environ[key]
    run()
