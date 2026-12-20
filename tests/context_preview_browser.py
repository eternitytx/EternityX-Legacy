"""Local-only desktop verification. Credentials are disposable and travel over stdin."""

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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assist import Assistant
from memory import Store, new_id
from recall import app_for
from test_agent_lookup import Encoder


def run(access):
    with (tempfile.TemporaryDirectory() as home, socket.socket() as sock,
          patch.object(Assistant, "config", return_value=None)):
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        store = Store(home, Encoder())
        store.encoder.name = "offline"
        studio = store.issue("Kit", "Lab", "Studio", "studio", True)
        actor = store.auth(studio)
        label = "Codex" if access == "write" else "Desk reader"
        reader = store.auth(store.issue("Kit", "Lab", label, access, True, network=True))
        with store.db(True) as db:
            db.execute("INSERT INTO calls VALUES(?,?,?,?,?,?,?)",
                       (new_id(), "Lab", "Kit", "Earlier", "2023-01-01", "digest", "[]"))
        assert not store.context(reader, "灯塔分区")["items"]
        first = store.save(actor, dict(title="灯塔分区说明",
            body="省略的段落。" + "沿线。" * 210 + "灯塔分区东南侧为茶室。"))
        store.save(actor, dict(title="灯塔分区安排", body='灯塔分区北侧为书房。<img id="untrusted" src="x">'))
        expected = store.context(reader, "灯塔分区")
        assert len(expected["items"]) == 2
        app = app_for(store, port, agent_providers={})
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(300):
                if server.started:
                    break
                time.sleep(.03)
            assert server.started
            payload = [port, studio, reader["id"], first["id"], [r["content"] for r in expected["items"]], access]
            subprocess.run(["node", str(Path(__file__).with_suffix(".cjs"))], input=json.dumps(payload),
                           text=True, check=True, timeout=80)
        finally:
            server.should_exit = True
            thread.join(8)


if __name__ == "__main__":
    for name in list(os.environ):
        if name.startswith("RECALL_"):
            del os.environ[name]
    for mode in ("write", "read"):
        run(mode)
