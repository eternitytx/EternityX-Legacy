"""Run the real Studio/SQLite settings path on loopback, with no model worker."""

import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_models
import agent_queue
import astra_daily
import automation_api as api
import daily_full
import device_registry as devices
import learn_store
from assist import Assistant
from memory import Store
from recall import app_for
from test_agent_pipeline import PROVIDERS
from test_store import Stub


def seed(store):
    who = ("工作室", "测试成员")
    queue = agent_queue.Queue(store, None, providers=PROVIDERS)
    key = store.issue(who[1], who[0], "Studio", "studio", True)
    admin = store.auth(key)
    store.save(admin, dict(title="印刷", body="版面保留两列。"))
    store.save(store.auth(store.issue("其他成员", who[0], "Studio", "studio", True)),
               dict(title="隔离样本", body="其他成员的私人说明。"))
    with store.db(True) as db:
        learn_store.bump(db, who)
        db.execute("UPDATE learn_settings SET enabled=1 WHERE project=? AND owner=?", who)
    with store.db() as db:
        db.executescript(devices.SCHEMA)

    def locate(device, installation, channel, program, name):
        token = store.issue(who[1], who[0], program, "write", True)
        uid = store.auth(token)["id"]
        challenge = secrets.token_bytes(32)
        info = dict(installation=installation, computer=device, system="macOS 27.3",
                    channel=channel, program=program, agent=name)
        with store.db(True) as db:
            devices.locate_existing(db, who, uid, info, challenge=challenge,
                response=hmac.digest(bytes.fromhex(devices.digest(token)), challenge, "sha256"))
        return uid

    sources = []
    for device in ("工作室 MacBook Pro", "工作室 Mac mini"):
        installation = secrets.token_hex(16)
        for channel, program, name in (("codex", "Codex Desktop", "开发助手"), ("hermes", "Hermes", "笔记助手")):
            uid = locate(device, installation, channel, program, name)
            sources.append(uid)
            with store.db(True) as db:
                learn_store.bind(db, who, uid, True, channel, device)
                learn_store.pin(db, who, uid, secrets.token_hex(32))
                db.execute("INSERT INTO learn_source_names VALUES(?,?,?,?)", (uid, device, program, name))
    for name in ("印刷", "摄影", "运营", "测试"):
        locate(device, installation, "hermes", "Hermes Agent", name)
    def legacy(label):
        return store.auth(store.issue(who[1], who[0], label, "write", True, network=True), network=True)
    a, b = (legacy("移动工作机") for _ in range(2))
    general = legacy("Recall HTTP API")
    legacy(device)  # A name collision with no verified placement.
    store.search(a, "印刷", 1)
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "config"
        config.mkdir(mode=0o700)
        for name, item in (("studio.json",dict(project=who[0],user=who[1])),
                           ("http-client.json",{"id":general["id"],"ref":"test"})):
            (config / name).write_text(json.dumps(item))
            (config / name).chmod(0o600)
        with store.db(True) as db:
            devices.label_legacy(db, who, [a["id"], b["id"]], computer="移动工作机", harness="codex")
            devices.label_legacy(db, who, [general["id"]], operator_root=Path(tmp))
    devices.note_success(store, a, "MCP", int(time.time()))
    choice = dict(mode="managed", providers=["astra","flash"], sources=sources)
    preview = api.manage(queue, admin, api.Preview(op="preview", **choice))
    api.manage(queue, admin, api.Apply(op="apply", fingerprint=preview["fingerprint"], consent=True, **choice))
    with store.db(True) as db:
        astra_daily.configure(db, who, queue, enabled=True, hour=3)
        assert daily_full.authorize(db, who, queue)
    return key, sources


def run():
    with (
        tempfile.TemporaryDirectory() as lab, socket.socket() as sock,
        patch.dict(os.environ, {"HOME":lab, "RECALL_FILE_GUARD":""}),
        patch.object(Assistant, "config", return_value=None),
        patch.object(agent_models, "complete", side_effect=AssertionError("unexpected model call")) as calls,
    ):
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        store = Store(lab, Stub())
        key, ids = seed(store)
        app = app_for(store, port, agent_providers=PROVIDERS)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                                lifespan="off", access_log=False, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets":[sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(300):
                if server.started:
                    break
                time.sleep(.025)
            assert server.started
            subprocess.run(["node", str(Path(__file__).with_suffix(".cjs"))],
                           input=json.dumps([port, key, ids]), text=True, check=True, timeout=65)
            calls.assert_not_called()
        finally:
            server.should_exit = True
            thread.join(5)


if __name__ == "__main__":
    for variable in list(os.environ):
        if variable.startswith("RECALL_"):
            del os.environ[variable]
    run()
