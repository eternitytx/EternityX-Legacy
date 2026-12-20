"""Offline integration of the real event, policy, agent, ledger and store code."""

import json
import tempfile
import time
from unittest import TestCase
from unittest.mock import patch

import agent_ledger
import agent_models as models
import agent_policy
import agent_queue
import automation_policy as policy
import learn_store
import learn_worker
import managed_learning as managed
import memory_events as events
from memory import Store, digest, stamp
from test_agent_pipeline import PROVIDERS, USAGE
from test_store import Stub


class ManagedLearning(TestCase):
    who = ("lab", "a")
    proof = "9" * 64

    def setUp(self):
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()), Stub())
        self.queue = agent_queue.Queue(self.store, None, providers=PROVIDERS)
        self.call = self.enterContext(patch.object(models, "complete", side_effect=self.reply))
        self.writer = self.key("a", "Hermes")
        self.admin = self.key("a", "Studio", access="studio")
        self.other = self.key("b", "Hermes")
        with self.store.db() as db:
            db.executescript(managed.SCHEMA)
        with self.store.db(True) as db:
            learn_store.bump(db, self.who)
            db.execute("UPDATE learn_settings SET enabled=1")
            learn_store.bind(db, self.who, self.writer["id"], True, "hermes", "Desk A")
            learn_store.pin(db, self.who, self.writer["id"], self.proof)

    def key(self, owner, client, access="write"):
        return self.store.auth(self.store.issue(owner, self.who[0], client, access, True))

    def mode(self, mode):
        with self.store.db(True) as db:
            version = policy.generation(db, self.who) + 1
            events.cancel(db, self.who)
            managed.cancel(db, self.who)
            providers = policy.bindings(self.queue, self.who, PROVIDERS)
            uid = self.writer["id"]
            sources = {uid: policy.paired(db, self.who, uid)}
            db.execute("INSERT OR REPLACE INTO automation_modes VALUES(?,?,?,?,?,?,?)",
                       (*self.who, mode, version, json.dumps(providers), json.dumps(sources), stamp()))

    def save(self, title, body, actor=None, **kw):
        return self.store.save(actor or self.writer, dict(title=title, body=body, **kw))

    def drain(self, cloud=False):
        for _ in range(30):
            if not managed.batch(self.queue, cloud):
                return
        self.fail("worker did not become idle")

    def reply(self, provider, model, message):
        rows = json.loads(message["text"])
        proposals = [dict(title=n["body"], kind="fact", body=n["body"],
                          evidence=[dict(source=n["source"], quote=n["body"])]) for n in rows]
        return models.Reply(dict(proposals=proposals), USAGE, models.VERSIONS[provider][-1])

    def test_paired_learning_to_review_undo_and_empty_inbox_due(self):
        self.mode("managed")
        event = learn_store.Delivery(event_id=digest("one"), occurred_at=int(time.time()), channel="hermes",
            items=[dict(origin="user", snippet="默认用中文输出周报。")])

        def classify(provider, model, message):
            answer = self.reply(provider, model, message)
            answer.item["proposals"][0]["kind"] = "preference"
            answer.item["proposals"][0]["body"] += "。"
            return answer

        self.call.side_effect = classify
        for accepted in (1, 0):
            receipt = learn_store.enqueue(self.queue, self.writer, event, self.proof)
            self.assertEqual(receipt["accepted"], accepted)
        self.assertTrue(learn_worker.batch(self.queue, False))
        self.drain()
        self.drain(True)
        self.assertEqual(self.call.call_count, 1)
        args = self.call.call_args.args
        self.assertEqual(args[0], "flash")
        self.assertEqual(set(json.loads(args[2]["text"])[0]), {"source", "title", "body"})
        with self.store.db(True) as db:
            item, = managed.suggestions(db, self.who, self.queue)["items"]
            evidence, = item["suggestions"][0]["evidence"]
            self.assertEqual(evidence["source"], "learning")
            self.assertTrue(evidence["source_event"])
            self.assertEqual(item["usage"], USAGE)
            self.assertEqual(item["model"], models.VERSIONS["flash"][-1])
            self.assertEqual(managed.suggestions(db, ("lab", "b"), self.queue)["total"], 0)
            for op, state in (("accept", "accepted"), ("undo", "undone")):
                result = managed.review(db, self.who, self.queue, item["job"], op)
                self.assertEqual(result["state"], state)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0], 1)
            self.assertFalse(events.replay(db, self.who, evidence["event"], 1))
            db.execute("UPDATE memory_work SET due=1 WHERE state='done'")
        self.drain()
        self.drain(True)
        self.assertEqual(self.call.call_count, 1)
        with self.store.db() as db:
            self.assertEqual(events.stats(db, self.who)["reasons"], {"due_checked": 1})
            self.assertEqual(managed.overview(db, self.who)["usage"][0]["total_tokens"], 180)
            self.assertEqual(managed.suggestions(db, self.who, self.queue)["total"], 0)

    def test_legacy_backfill_local_and_scope_denials(self):
        old = self.save("旧做法", "提交前先核对样本。")
        self.save("别人", "不属于该成员。", self.other)
        self.save("过期通知", "已经归档。", self.admin, status="archived")
        self.save("编辑", "人工编辑内容。", self.admin)
        self.save("使用限制", "只能在本机保留。" + "已核实。" * 100 + "禁止外发。")
        with self.store.db(True) as db:
            db.execute("DELETE FROM memory_events WHERE note=?", (old["id"],))
        self.assertFalse(managed.batch(self.queue, False))
        self.mode("local")
        self.drain()
        self.mode("managed")
        self.drain()
        self.assertFalse(managed.batch(self.queue, True))
        self.call.assert_not_called()
        with self.store.db() as db:
            stats = events.stats(db, self.who)
            self.assertEqual((stats["scanned"], stats["done"], stats["ignored"]), (4, 2, 2))
            self.assertEqual(stats["sources"]["historical"], 1)
            self.assertEqual(stats["reasons"]["archived"], 1)

    def test_conflict_direct_astra_pair_dedup_and_revision_invalidation(self):
        self.mode("managed")
        a = self.save("数据汇总服务甲", "数据汇总服务已发布。")
        self.save("数据汇总服务乙", "数据汇总服务未发布。")
        self.drain()
        self.drain(True)
        self.assertEqual([c.args[0] for c in self.call.call_args_list], ["astra"])
        with self.store.db() as db:
            items = managed.suggestions(db, self.who, self.queue)["items"]
            item, = [s for s in items if s["provider"] == "astra"]
            self.assertEqual((item["route"], len(item["suggestions"])), ("conflict", 2))
        self.save("数据汇总服务甲", "更新后另行核对。", self.admin, id=a["id"], revision=1)
        with self.store.db() as db:
            self.assertEqual(managed.suggestions(db, self.who, self.queue)["total"], 0)
            with self.assertRaises(ValueError):
                managed.review(db, self.who, self.queue, item["job"], "accept")

    def test_pause_during_model_and_uncertain_restart_settle_without_resubmit(self):
        self.mode("managed")
        self.save("第一项", "汉字顺序采用拼音排列。")
        self.drain()

        def pause(*args):
            self.mode("paused")
            return self.reply(*args)

        self.call.side_effect = pause
        self.drain(True)
        with self.store.db() as db:
            self.assertEqual(managed.overview(db, self.who)["usage"][0]["total_tokens"], 180)
            self.assertEqual(managed.suggestions(db, self.who, self.queue)["total"], 0)
        self.mode("managed")
        self.save("样本标记", "标记颜色设为灰蓝。")
        self.drain()
        self.assertTrue(managed._reserve(self.queue))
        with self.store.db(True) as db:
            agent_ledger.recover(db)
            self.assertEqual(managed.recover(db), 1)
        self.drain()
        self.drain(True)
        self.assertEqual(self.call.call_count, 1)
        with self.store.db() as db:
            result = managed.overview(db, self.who)
            self.assertEqual(result["unknown"], 1)
            self.assertEqual(sum(r["unknown"] for r in result["usage"]), 1)

    def test_opted_in_topic_pages_stay_bounded_and_cannot_invent_a_release(self):
        import project_briefs
        import project_discovery

        self.mode("managed")
        with self.store.db(True) as db:
            db.execute("INSERT INTO discovery_spaces VALUES(?,?)", self.who)
        for i in range(10):
            self.save(f"青枫项目的记录{i}", f"青枫项目已完成第{i}项测试。", self.admin)
        project_discovery.tick(self.store)
        with self.store.db(True) as db:
            db.execute("UPDATE discovery_index SET decision='accept'")
            view = project_discovery.overview(db, self.admin, self.store.encoder, PROVIDERS)
            cmd = project_discovery.Action(op="brief_on", topic="青枫", provider="astra")
            project_briefs.configure(db, self.who, view, cmd, PROVIDERS)

        def summarize(provider, model, message):
            rows = json.loads(message["text"])
            self.assertLessEqual(len(rows), 8)
            self.assertLessEqual(len(message["text"]), 2000)
            point = dict(section="进度", summary="已经正式发布。", source=1, quote=rows[0]["body"])
            return models.Reply({"items": [point]}, USAGE, model.model)

        self.call.side_effect = summarize
        for active in (True, True, False):
            self.assertEqual(project_briefs.batch(self.queue), active)
        self.assertEqual(self.call.call_count, 2)
        with self.store.db() as db:
            view = project_discovery.overview(db, self.admin, self.store.encoder, PROVIDERS)
            info = view["groups"][0]["brief"]
            self.assertEqual((info["pages"], info["covered"], info["tokens"]), (2, 10, 360))
            self.assertNotIn("正式发布", str(info["items"]))

    def test_mode_round_trip_does_not_rebill_or_revive_old_results(self):
        self.mode("managed")
        self.save("签收", "签收时先检查封条。")
        self.drain()
        self.drain(True)
        self.save("盘点", "结束后核对剩余数量。")
        self.call.side_effect = models.CallError("timeout")
        self.drain()
        self.drain(True)
        self.assertEqual(self.call.call_count, 2)
        for mode in ("local", "managed", "paused", "managed"):
            self.mode(mode)
            self.drain()
            self.drain(True)
            with self.store.db() as db:
                self.assertEqual(managed.suggestions(db, self.who, self.queue)["total"], 0)
                self.assertEqual(sum(u["unknown"] for u in managed.overview(db, self.who)["usage"]), 1)
        self.assertEqual(self.call.call_count, 2)

    def test_private_mark_during_dispatch_and_timeout_never_fall_back(self):
        self.mode("managed")
        saved = self.save("周报风格", "周报正文需要列出实际进度。")
        self.drain()

        def protect(*args):
            with self.store.db(True) as db:
                agent_policy.protect(db, self.who, agent_policy.Private(
                    op="private", note=saved["id"], revision=1, enabled=True))
            return self.reply(*args)

        self.call.side_effect = protect
        self.drain(True)
        self.call.side_effect = models.CallError("timeout")
        self.save("计量标准", "工作量使用小时计数。")
        self.drain()
        self.drain(True)
        self.assertEqual([c.args[0] for c in self.call.call_args_list], ["flash", "flash"])
        with self.store.db() as db:
            self.assertEqual(managed.suggestions(db, self.who, self.queue)["total"], 0)
            self.assertEqual(managed.overview(db, self.who)["unknown"], 1)
