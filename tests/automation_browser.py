"""Run tests/automation_live.cjs against a disposable loopback server and real SQLite workers."""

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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import agent_ledger
import agent_models
import agent_queue
import automation_api
from assist import Assistant
import learn_store
import learn_worker
import managed_learning
import memory_events
from memory import Store, digest, new_id, stamp
import ov_sync
from recall import app_for
from test_agent_pipeline import PROVIDERS, USAGE
from test_store import Stub

WHO = ("lab", "a")
SECOND_PLAN = {"rows":[{"source":1, "title":"紫藤校样", "body":"紫藤校样默认采用双面打印。", "topics":[]}]}


def receipts(store, queue, keys):
    # Use only in-memory sample rows and the importer's local SQL transaction.
    def row(owner, name):
        uid, now = new_id(), stamp()
        return dict(id=new_id(), note_id=uid, key_id=digest(uid), uri="local", hosts=[],
                    project="lab", owner=owner, scope="private", source_date=now[:10], modified=now,
                    category="preferences", lane="memory", kind="preference", title=name + "校样",
                    body=name + "校样默认采用双面打印。", source_hash=digest(name), flags=[], canonical="")

    receipts = [row("a", "石桥"), row("b", "紫藤")]
    ov_sync.apply(store, receipts, {"spaces": {}})
    # Simulate another owner's older, now partial permission for a changing inventory.
    actor = store.auth(keys[1])
    choices = dict(mode="managed", sources=[], providers=["astra"], existing=True)
    preview = automation_api.manage(queue, actor, automation_api.Preview(op="preview", **choices))
    assert preview["existing"] == {"eligible": 1, "selected": 1}
    automation_api.manage(queue, actor, automation_api.Apply(
        op="apply", fingerprint=preview["fingerprint"], consent=True, **choices))
    ov_sync.apply(store, receipts + [row("b", "茶树")], {"spaces": {}})


def seed(store):
    queue = agent_queue.Queue(store, None, providers=PROVIDERS)
    keys = [store.issue(user, space, "Studio", "studio", True)
            for space, user in (WHO, ("lab", "b"), ("bay", "a"))]
    keys.append(store.issue("a", "lab", "Team", "studio", False))
    for key in keys[1:3]:
        store.save(store.auth(key), dict(title="邻居私有样本", body="仅供隔离检查。"))
    hosts = {}
    with store.db(True) as db:
        learn_store.bump(db, WHO)
        db.execute("UPDATE learn_settings SET enabled=1 WHERE project=? AND owner=?", WHO)
        # A settled and an unknown bill must never be presented as a complete total.
        for provider, usage in (("flash", USAGE), ("astra", {})):
            uid = new_id()
            agent_ledger.reserve(db, WHO, uid, provider, PROVIDERS[provider].model, 1024,
                                 {provider: dict(calls=100, tokens=100_000)})
            agent_ledger.finish(db, WHO, uid, provider, "ok" if usage else "error", usage, 115)
    for channel, device, program, name in (
        ("hermes", "甲机", "Hermes", "个人助手"),
        ("codex", "乙机", "Codex Desktop", "开发助手"),
    ):
        actor = store.auth(store.issue("a", "lab", program, "write", True))
        proof = secrets.token_hex(32)
        hosts[channel] = (actor, proof)
        with store.db(True) as db:
            uid = actor["id"]
            learn_store.bind(db, WHO, uid, True, channel, device)
            learn_store.pin(db, WHO, uid, proof)
            db.execute("INSERT INTO learn_source_names VALUES(?,?,?,?)", (uid, device, program, name))
            db.execute("INSERT INTO automation_activity VALUES(?,?,?,?)",
                       (uid, int(time.time()/60), json.dumps(dict(started=8, finished=7, skipped=2,
                       accepted=4, offline=1, waiting=1, pending=2)), int(time.time())))

    def submit(channel, snippet, origin="user"):
        actor, proof = hosts[channel]
        delivery = learn_store.Delivery(
            event_id=secrets.token_hex(32), occurred_at=int(time.time()), channel=channel,
            items=[dict(snippet=snippet, origin=origin)],
        )
        assert learn_store.enqueue(queue, actor, delivery, proof)["accepted"] == 1
        assert learn_worker.batch(queue, False)

    submit("hermes", "我确认青枫项目先在甲机试运行。")
    submit("hermes", "我确认青枫项目先在甲机试运行。")
    submit("hermes", "默认用中文输出周报。")
    submit("codex", "更正：青枫项目的试运行位置从甲机改为乙机。")
    submit("hermes", "我确认青枫项目先在丙机试运行。")
    submit("codex", "蓝杉项目的回归测试已通过。", "assistant")
    for name in ("装订说明", "纸张说明"):
        store.save(store.auth(keys[0]), dict(title=name, body="蓝色封面每本装订三十页。"))
    # Generate policy outcomes through the actual worker. The two pairs exercise
    # different paths: weak local discovery and a conflict outside the Astra grant.
    admin = store.auth(keys[0])
    for title, body in (
        ("陶艺工作室准备", "陶艺工作室使用白瓷釉料。"),
        ("陶艺工作室流程", "陶艺工作室需要准备拉坯机。"),
        ("数据汇总服务甲", "数据汇总服务已发布。"),
        ("数据汇总服务乙", "数据汇总服务未发布。"),
        ("长清单", "\n".join(f"材料编号 {i}" for i in range(16))),
    ):
        store.save(admin, dict(title=title, body=body))
    private = store.save(admin, dict(title="纸质日历", body="星期一标记为蓝色。"))
    with store.db(True) as db:
        db.execute("INSERT INTO agent_private VALUES(?,?,?)", (*WHO, private["id"]))
    store.save(admin, dict(title="青枫试验", body="备用分支只做方案记录。", kind="event",
                           record=dict(topic="青枫", branch="备用", stage="proposed",
                                       evidence="备用方案", certainty="reported")))
    sample = store.save(store.auth(keys[0]), dict(title="青枫测试", body="验收分支的本地测试已通过。",
               kind="event", record=dict(topic="青枫", branch="验收", stage="tested",
                                         evidence="本地测试记录", certainty="confirmed")))
    receipts(store, queue, keys)
    return keys, sample["id"]


def reply(provider, model, message):
    # Only the two sample providers are ever configured. This replaces transport itself.
    assert provider in PROVIDERS and model is PROVIDERS[provider]
    data = json.loads(message["text"])
    if provider == "astra":
        # Only the second account authorized Astra, before its second import.
        assert data == SECOND_PLAN
        return agent_models.Reply(dict(action="stop", focus=1, goal="theme"), USAGE, model.model)
    if any("校样" in r["body"] for r in data):
        assert len(data) == 1 and data[0]["body"] == "石桥校样默认采用双面打印。"
        return agent_models.Reply(dict(proposals=[]), USAGE, agent_models.VERSIONS[provider][-1])
    rows = [dict(title=r["body"], body=r["body"],
                 kind="preference" if "默认语言" in r["body"] else "fact",
                 evidence=[dict(source=r["source"], quote=r["body"])]) for r in data]
    return agent_models.Reply(dict(proposals=rows), USAGE, agent_models.VERSIONS[provider][-1])


def run():
    with (
        tempfile.TemporaryDirectory() as lab, socket.socket() as sock,
        patch.object(Assistant, "config", return_value=None),
        patch.object(agent_models, "complete", side_effect=reply) as calls,
    ):
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        store = Store(lab, Stub())
        keys, delayed = seed(store)
        with store.db() as db:
            baseline = db.execute("SELECT max(seq) FROM agent_ledger").fetchone()[0]
        analyze = managed_learning._analyze

        def fail_once(queue, who, event):
            # Seed one explicit, replayable local failure without delaying the whole test.
            if (who == WHO and event["note"] == delayed and
                    event["generation"] == 2 and event["attempts"] == 1):
                with queue.store.db(True) as db:
                    assert memory_events.finish(db, who, event, "failed", reason="local_error")
                return False
            return analyze(queue, who, event)

        app = app_for(store, port, agent_providers=PROVIDERS)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                                access_log=False, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(300):
                if server.started:
                    break
                time.sleep(.03)
            assert server.started
            with patch.object(managed_learning, "_analyze", side_effect=fail_once):
                subprocess.run(["node", str(Path(__file__).with_name("automation_live.cjs"))],
                               input=json.dumps([port, keys]), text=True, check=True, timeout=100)
            with store.db() as db:
                billed = list(map(tuple, db.execute(
                    "SELECT project,owner,provider FROM agent_ledger WHERE seq>? ORDER BY seq", (baseline,))))
            assert all(x in [("lab","a","flash"), ("lab","b","astra")] for x in billed)
            assert len(billed) == len(calls.call_args_list)
            for call in calls.call_args_list:
                text = call.args[2]["text"]
                if call.args[0] == "astra":
                    assert json.loads(text) == SECOND_PLAN
                else:
                    assert call.args[0] == "flash" and not any(word in text for word in ("紫藤","茶树","邻居"))
            assert sum("石桥校样" in c.args[2]["text"] for c in calls.call_args_list) == 1
        finally:
            server.should_exit = True
            thread.join(8)


if __name__ == "__main__":
    for key in list(os.environ):
        if key.startswith("RECALL_"):
            del os.environ[key]
    run()
