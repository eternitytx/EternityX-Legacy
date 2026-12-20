"""Paired hook and Provider on the same isolated HTTP service, with synthetic notes only."""

import json
import time
import unittest

import test_bridge_v2 as fixtures
from adapters import Recall
from adapters.recall import activity, delivery
from test_agent import until
import retrieval_feedback


class Feedback(unittest.TestCase):
    def setUp(self):
        self.lab = fixtures.LearningPair()
        self.addCleanup(self.lab.doCleanups)
        self.lab.setUp()
        self.api = Recall(self.lab.codex)
        self.hermes = self.lab.hermes

    def submit(self, turn, message):
        self.lab.event(turn, message)
        self.lab.event(turn)
        delivery.flush(self.api)
        until(lambda: any(e["evidence"] == message and e["status"] not in {"queued", "running"}
                          for e in self.lab.manage()["items"]))
        return next(e for e in self.lab.manage()["items"] if e["evidence"] == message)

    def query(self, tick, text):
        self.hermes.on_turn_start(tick, text)
        return self.hermes.prefetch(text)

    def test_alias_continuation_and_revocation(self):
        self.submit("trial", "我确认青枫项目先在甲机试运行。")
        self.assertNotIn("甲机", self.query(1, "继续青帆"))
        proof = self.submit("alias", "我确认青帆就是青枫项目的简称。")
        self.assertEqual(proof["retrieval"]["target"], "new")
        self.assertIn("甲机", self.query(2, "继续青帆"))
        status = self.query(3, "青帆部署到哪了？")
        self.assertIn("甲机", status)
        self.assertIn("尚无上线证据", status)
        self.lab.manage("undo", ids=[proof["id"]])
        self.assertFalse(self.query(4, "上线了吗？"))
        self.assertNotIn("甲机", self.query(5, "继续青帆"))
        self.assertNotIn("甲机", self.query(6, "青帆部署到哪了？"))
        self.assertIn("甲机", self.query(7, "继续青枫"))

    def test_out_of_order_and_retry(self):
        first = "以后周报一律使用中文。"
        second = "以后月报一律使用英语。"
        self.query(1, first)
        self.query(2, second)
        for question in (second, first):
            self.assertTrue(self.hermes.sync_turn(question, "好的。", session_id=self.hermes.session))
        delivery.flush(self.hermes.api)
        until(lambda: len(self.lab.manage()["items"]) == 2)
        self.assertEqual(self.lab.manage()["feedback"]["linked"], 2)
        self.hermes.prefetch(second)
        self.assertEqual(self.lab.manage()["feedback"]["reads"], 2)
        with self.lab.store.db() as db:
            links = db.execute("""SELECT t.complete,e.event,e.evidence FROM automation_turns t
                       JOIN learn_events e ON e.client=t.client AND e.event=t.complete
                       ORDER BY t.rowid""").fetchall()
        self.assertEqual([r[2] for r in links], [first, second])
        self.assertEqual(len({r[0] for r in links}), 2)

    def test_binding_no_raw_queries_or_key_and_expiry(self):
        question = "请问青枫项目上次到了哪一步？"
        body = dict(query=question, limit=4)
        token = activity.turn_header(self.api, ("codex", "private-session", "turn-1"), body)

        def read(api, content, signed):
            r = self.lab.http.post("/v1/context", json=content, headers={
                "Authorization": "Bearer " + api.token, "X-Recall-Turn": signed})
            self.assertEqual(r.status_code, 200)

        read(self.hermes.api, body, token)
        read(self.api, dict(body, branch="release"), token)
        read(self.api, dict(body, query="青帆项目呢？"), token)
        read(self.api, body, "invalid")
        self.lab.event("rejected", "不要记忆，我现在的项目是青枫。")
        self.assertEqual(self.lab.manage()["feedback"]["reads"], 0)
        read(self.api, body, token)
        read(self.api, body, token)
        self.assertEqual(self.lab.manage()["feedback"]["reads"], 1)
        with self.lab.store.db(True) as db:
            saved = json.dumps([list(r) for r in db.execute("SELECT * FROM automation_turns")],
                               ensure_ascii=False)
            for denied in (question, "private-session", "turn-1", self.api.learning_proof, self.api.token):
                self.assertNotIn(denied, saved)
            db.execute("UPDATE automation_turns SET received=?", (int(time.time()) - 73 * 3600,))
        self.assertEqual(self.lab.manage()["feedback"]["reads"], 0)
        retrieval_feedback.prune(self.lab.store)
        with self.lab.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM automation_turns").fetchone()[0], 0)

    def test_paired_read_matches_only_exact_event_even_when_write_arrives_first(self):
        msg = "我确认青枫项目先在甲机试运行。"
        delivery.prompt(self.api, "main", "one", str(self.lab.workspace), msg, started=time.time(), branch="")
        delivery.stop(self.api, "main", "one", str(self.lab.workspace), "好的。")
        delivery.flush(self.api)
        until(lambda: any(r["status"] == "added" for r in self.lab.manage()["items"]))
        self.assertIn("甲机", self.api.automatic_context("继续青枫")[0])
        self.api.automatic_context(msg, turn=("codex", "main", "two"))
        self.assertEqual(self.lab.manage()["feedback"]["linked"], 0)
        self.api.automatic_context(msg, turn=("codex", "main", "one"))
        self.assertEqual(self.lab.manage()["feedback"]["linked"], 1)
        self.lab.store.save(self.lab.store.auth(self.lab.studio), {
            "title": "海棠项目的试运行位置", "body": "海棠项目的试运行位置为丙机",
            "status": "active", "scope": "private", "kind": "decision"})
        self.lab.manage("settings", enabled=False, policy="balanced", model="rules", threshold=.94)
        self.api.automatic_context(msg, turn=("codex", "main", "three"))
        self.assertEqual(self.lab.manage()["feedback"]["reads"], 0)
        # A revoked learning origin is no longer usable. Independent manual facts remain available.
        self.assertNotIn("甲机", self.api.automatic_context("继续青枫")[0])
        self.assertIn("丙机", self.api.automatic_context("继续海棠")[0])
