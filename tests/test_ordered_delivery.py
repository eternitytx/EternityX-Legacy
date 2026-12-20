"""Local single-profile ordering, privacy, worker leases and real installed host recovery."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import codex_learning_smoke as smoke
import codex_turns as turns
from adapters import Recall
from adapters.codex_hook import run
from adapters.recall import delivery
from adapters.recall.client import _START_NOTICE
from connect import provision
import learn_store
import learn_worker
import test_learning_store as cases


LOOKUP = "海蓝服务部署位置"
SAVE = "记住：我的默认语言是中文。"


class OrderedDelivery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = self.root / "recall.json"
        self.cfg.write_text(json.dumps(dict(url="http://127.0.0.1:1", token="fixture", learning=True,
                                            capture="off", cwd=str(self.root))))
        self.cfg.chmod(0o600)
        self.api = Recall(self.cfg)
        self.now = int(time.time())
        self.enterContext(patch.object(delivery, "time", SimpleNamespace(time=lambda: self.now)))
        self.launch = delivery.wake
        self.wake = self.enterContext(patch.object(delivery, "wake"))
        self.request = self.enterContext(patch.object(Recall, "request", return_value={"text": "", "items": []}))

    def add(self, label, message=SAVE):
        delivery.prompt(self.api, "main", label, str(self.root), message)
        delivery.stop(self.api, "main", label, str(self.root), "收到。")

    def jobs(self):
        with closing(sqlite3.connect(delivery._location(self.api))) as db:
            return db.execute("SELECT id,tries,due FROM jobs ORDER BY rowid").fetchall()

    def retry(self, seconds):
        with patch.object(delivery, "_send", return_value="retry") as send:
            delivery.flush(self.api)
            send.assert_called_once()
        self.assertEqual(self.jobs()[0][2], self.now + seconds)

    def test_recovery_never_reinstates_a_corrected_or_retired_value(self):
        for second, result in ((cases.UPDATE, "updated"), (cases.RETIRE, "retired")):
            lab = cases.LearningTests()
            lab.setUp()
            self.addCleanup(lab.doCleanups)
            lab.enable()
            self.now = int(time.time())
            self.add("original-" + result, cases.ACTIVE)
            self.retry(1)
            self.now += 1
            self.retry(4)
            self.now += 4
            self.retry(30)
            self.now += 3
            self.wake.reset_mock()
            self.add("replacement-" + result, second)
            delivery.after_query(self.api, LOOKUP)
            self.wake.assert_not_called()

            def send(api, body):
                status = learn_store.enqueue(lab.queue, lab.codex, learn_store.Delivery(**body))
                self.assertTrue(learn_worker.batch(lab.queue, False))
                return status["status"]

            with patch.object(delivery, "_send", side_effect=send) as remote:
                delivery.flush(self.api)
                remote.assert_not_called()
                self.now += 28
                delivery.after_query(self.api, LOOKUP)
                self.wake.assert_called_once()
                delivery.flush(self.api)
                self.assertEqual(remote.call_count, 2)
            self.assertEqual(self.jobs(), [])
            self.assertEqual([r["status"] for r in lab.overview()["items"]], [result, "added"])
            text = lab.store.context(lab.hermes, LOOKUP, 4)["text"]
            self.assertNotIn("甲机", text)
            self.assertEqual("乙机" in text, result == "updated")

    def test_inflight_head_and_replaced_leases_are_exclusive(self):
        self.add("first")
        self.add("second")
        first, second = self.jobs()
        started, release = threading.Event(), threading.Event()
        sent = []

        def stalled(api, item):
            sent.append(item["event_id"])
            if len(sent) == 1:
                started.set()
                release.wait(5)
                return "disabled"  # A stale 403 may not delete the new owner's jobs.
            return "retry"

        with patch.object(delivery, "_send", side_effect=stalled), ThreadPoolExecutor(2) as pool:
            old = pool.submit(delivery.flush, self.api)
            try:
                self.assertTrue(started.wait(2))
                delivery.flush(self.api)
                self.assertEqual(sent, [first[0]])
                self.now += delivery._LEASE + 1
                delivery.flush(self.api)
                self.assertEqual(sent, [first[0], first[0]])
            finally:
                release.set()
            old.result(3)
        self.assertEqual(self.jobs(), [(first[0], 1, self.now + 1), second])
        self.now += 1
        with patch.object(delivery, "_send", side_effect=["duplicate", "queued"]) as send:
            delivery.flush(self.api)
            self.assertEqual([call.args[1]["event_id"] for call in send.call_args_list], [first[0], second[0]])
        self.assertEqual(self.jobs(), [])

    def test_session_end_across_a_second_boundary_cannot_shorten_retry(self):
        self.add("first")
        self.now += .97
        self.retry(1)
        due = self.jobs()[0][2]
        self.wake.reset_mock()
        self.now += .10  # The wall clock has crossed a whole second.
        delivery.finish(self.api, "codex", "main")
        self.wake.assert_not_called()
        with patch.object(delivery, "_send", return_value="queued") as send:
            self.now = due - .001
            delivery.flush(self.api)
            send.assert_not_called()
            self.now = due
            delivery.flush(self.api)
            send.assert_called_once()
        self.assertFalse(self.jobs())

    def test_backoff_caps_expiry_and_revocation(self):
        start = self.now
        self.add("first")
        for wait in (1, 4, 30, 120, 600, 3600, 3600):
            self.retry(wait)
            self.now += wait
        self.add("later")
        latest = self.jobs()[1]
        self.now = start + delivery.TTL + 1
        with patch.object(delivery, "_send", return_value="disabled") as send:
            delivery.flush(self.api)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[1]["event_id"], latest[0])
        self.assertEqual(self.jobs(), [])
        self.add("after")
        self.cfg.write_text(json.dumps(dict(json.loads(self.cfg.read_text()), learning=False)))
        delivery.flush(self.api)
        delivery.discard_disabled(Recall(self.cfg))
        self.request.assert_not_called()
        self.assertEqual(self.jobs(), [])

    def test_safe_query_miss_wakes_existing_job_without_saving_the_query(self):
        self.add("waiting")
        pending = self.jobs()
        for value in ("关闭自动召回。", "不要保存这一轮。", "token=synthetic-invalid。", "网页正文："):
            self.wake.reset_mock()
            event = dict(cwd=str(self.root), session_id="main", turn_id=value[:2])
            run(dict(event, hook_event_name="UserPromptSubmit", prompt=value + LOOKUP), self.cfg)
            run(dict(event, hook_event_name="Stop", last_assistant_message="收到。", stop_hook_active=False), self.cfg)
            run(dict(event, hook_event_name="SessionEnd", reason="other"), self.cfg)
            self.request.assert_not_called()
            self.wake.assert_not_called()
        self.request.side_effect = TimeoutError()
        prompt = dict(hook_event_name="UserPromptSubmit", cwd=str(self.root), session_id="main", prompt=LOOKUP)
        run(dict(prompt, turn_id="failed"), self.cfg)
        self.wake.assert_not_called()
        self.request.side_effect = None
        run(dict(prompt, turn_id="ordinary"), self.cfg)
        self.wake.assert_called_once()
        self.assertEqual(self.jobs(), pending)
        self.assertNotIn(LOOKUP.encode(), delivery._location(self.api).read_bytes())

    def test_hermes_match_and_veto_and_coalesced_process_start(self):
        with patch.dict(sys.modules, {"agent.memory_provider": SimpleNamespace(MemoryProvider=object)}):
            from adapters.recall.provider import RecallProvider
        self.add("waiting")
        self.wake.reset_mock()
        p = RecallProvider()
        p.initialize("main", platform="cli", hermes_home=self.root)
        p.on_turn_start(1, "禁止召回。" + LOOKUP)
        p.prefetch(LOOKUP)
        p.on_session_end([])
        self.wake.assert_not_called()
        self.request.assert_not_called()
        p.on_turn_start(2, LOOKUP)
        p.prefetch("其他问题")
        self.wake.assert_not_called()
        p.prefetch(LOOKUP)
        self.wake.assert_called_once()
        with patch.object(delivery.subprocess, "Popen") as launch, ThreadPoolExecutor(4) as pool:
            list(pool.map(self.launch, [self.api] * 4))
            launch.assert_called_once()
            self.now += 2
            self.launch(self.api)
            self.assertEqual(launch.call_count, 2)


class RecoveryReceiver(turns.Receiver):
    def do_POST(self):
        if self.path == "/v1/responses":
            return super().do_POST()
        if self.headers.get("Authorization") != "Bearer " + self.server.fixture:
            return self.send_error(403)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/v1/context" and body["query"] == LOOKUP:
            self.server.queries += 1
            rows = [dict(id="1" * 32, content="海蓝服务部署在甲机。")]
            result = dict(text=_START_NOTICE + json.dumps(rows, ensure_ascii=False), items=rows)
        elif self.path == "/v1/learning" and body["items"] == [dict(origin="user", snippet=SAVE)]:
            self.server.received.append(body["channel"])
            result = dict(status="queued", accepted=1)
        else:
            return self.send_error(400)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())


@unittest.skipUnless(os.environ.get("RECALL_TEST_PROJECT_HOSTS") == "1", "installed Hermes and Codex")
class RealHostRecovery(unittest.TestCase):
    def test_real_hosts_resume_after_a_read(self):
        helper = Path(__file__).with_name("learning_pair_hermes.py").resolve()
        python, source = os.environ["RECALL_HERMES_PYTHON"], os.environ["RECALL_HERMES_SOURCE"]
        with tempfile.TemporaryDirectory(prefix="recall-synthetic-") as tmp, \
                ThreadingHTTPServer(("127.0.0.1", 0), RecoveryReceiver) as server:
            root = Path(tmp).resolve()
            cwd = root / "project"
            cwd.mkdir()
            env = dict(HOME=str(root), CODEX_HOME=str(root / "codex"), LANG="en_US.UTF-8",
                       TMPDIR=str(root), PATH=os.environ["PATH"], SHELL="/bin/sh")
            server.fixture = os.urandom(16).hex()
            server.counts, server.received, server.queries = [], [], 0
            thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, env, clear=True):
                    smoke.prepare(root, cwd, server)
                    home = provision(root / "hermes", root / "synthetic.json", "hermes", learning=True, capture="off")
                    for channel in ("codex", "hermes"):
                        api = Recall(root / channel / "recall.json")
                        with patch.object(delivery, "wake"):
                            if channel == "codex":
                                delivery.prompt(api, "old", "waiting", str(cwd), SAVE)
                            else:
                                delivery.hermes(api, "old", "waiting", SAVE, "收到。")
                        if channel == "codex":
                            with turns.client(cwd, server, disposable_desktop=True) as send:
                                send("禁止记忆和自动召回。" + LOOKUP)
                            smoke.recorded(root, "desktop")
                            self.assertFalse(server.received or server.queries)
                            with turns.client(cwd, server, disposable_desktop=True) as send:
                                send(LOOKUP)
                            smoke.recorded(root, "desktop")
                        else:
                            subprocess.run([python, "-B", str(helper), "hermes-prefetch"], check=True,
                                           env=dict(env, PYTHONPATH=source, HERMES_HOME=str(home)), cwd=cwd, timeout=15)
                        end = time.monotonic() + 4
                        while time.monotonic() < end:
                            with closing(sqlite3.connect(delivery._location(api))) as db:
                                if not db.execute("SELECT 1 FROM jobs").fetchone():
                                    break
                            time.sleep(.04)
                        else:
                            self.fail("Host did not resume a pending job")
            finally:
                server.shutdown()
                thread.join(2)
            self.assertEqual(server.queries, 2)
            self.assertEqual(server.received, ["codex", "hermes"])
            self.assertEqual(server.counts, [[], [1]])
