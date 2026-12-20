"""Incremental project handoffs on a synthetic event stream, with mock dispatch."""
from unittest import TestCase
from unittest.mock import patch

import agent_ledger
import agent_models
import managed_evidence
import managed_learning as managed
import memory_events
import project_briefs
import project_discovery
import test_managed_learning as fixture
from test_agent_pipeline import PROVIDERS


class ProjectHandoffs(TestCase):
    who = fixture.ManagedLearning.who
    proof = fixture.ManagedLearning.proof
    setUp = fixture.ManagedLearning.setUp
    key = fixture.ManagedLearning.key
    mode = fixture.ManagedLearning.mode
    save = fixture.ManagedLearning.save
    drain = fixture.ManagedLearning.drain
    reply = fixture.ManagedLearning.reply

    def items(self):
        with self.store.db() as db:
            return managed.handoffs(db, self.who)

    def off(self):
        with self.store.db(True) as db:
            project_briefs.configure(db, self.who, {}, project_discovery.Action(
                op="brief_off", topic="青枫"), PROVIDERS)

    def test_no_project_switch_or_approval_required(self):
        self.mode("managed")
        first = self.save("青枫项目的开发", "青枫项目已实现导出。")
        self.drain()
        self.drain(True)
        self.assertEqual(self.call.call_args.args[0], "flash")
        self.assertEqual(self.items()[0]["evidence"][0]["stage"], "implemented")
        second = self.save("青枫项目的验证", "导出测试已通过，尚未发布。")
        self.drain()
        group, = self.items()
        self.assertEqual(group["topic"], "青枫")
        self.assertEqual([e["note"] for e in group["evidence"]], [second["id"], first["id"]])
        self.assertEqual(group["evidence"][0]["stage"], "tested")
        self.assertTrue(all(e["revision"] == 1 and e["event"] for e in group["evidence"]))
        with self.store.db() as db:
            self.assertFalse(db.execute("SELECT * FROM project_briefs").fetchall())
            self.assertEqual(db.execute("SELECT count(*) FROM revisions").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM project_records").fetchone()[0], 0)
            self.assertEqual(db.execute("""SELECT count(*) FROM managed_tasks WHERE
                provider='local' AND route='handoff' AND state='done'""").fetchone()[0], 2)
            self.assertFalse(managed.handoffs(db, ("lab", "b")))
        self.save("改稿", "已撤回。", self.admin, id=second["id"], revision=1)
        self.assertEqual([e["note"] for e in self.items()[0]["evidence"]], [first["id"]])
        with patch("evolution.projection_exclusions", return_value={first["id"]}, create=True):
            self.assertFalse(self.items())

    def test_astra_conflict_and_off_while_queued(self):
        self.mode("managed")
        self.save("青枫项目的服务甲", "青枫服务已发布。")
        self.save("青枫项目的服务乙", "青枫服务未发布。")
        self.drain()
        self.assertEqual(self.items()[0]["task"], "audit")
        self.drain(True)
        self.assertEqual([call.args[0] for call in self.call.call_args_list], ["astra"])
        self.save("青枫项目的回归", "青枫项目回归通过。")
        self.drain()
        self.off()
        self.drain(True)
        self.assertEqual(self.call.call_count, 1)
        self.assertTrue(self.items())
        with self.store.db() as db:
            self.assertFalse(any(i["provider"] == "astra" for i in
                                 managed.suggestions(db, self.who, self.queue)["items"]))

    def test_off_survives_discovery_disable_and_blocks_mixed_sources(self):
        self.mode("managed")
        self.off()
        with self.store.db(True) as db:
            db.execute("INSERT INTO discovery_spaces VALUES(?,?)", self.who)
            db.execute("DELETE FROM discovery_spaces")
        cases = [
            self.save("青枫项目的进展", "开发已完成。"),
            self.save("其他项目的状态", "外部说明。" * 120 + "青枫项目已实现导出。"),
            self.save("独立表", "测试已通过。", record=dict(topic="青枫", branch="test")),
        ]
        with self.store.db() as db:
            for n in cases:
                event = memory_events.lookup(db, self.who, n["id"], 1)
                self.assertTrue(managed_evidence.has_brief(db, self.who, event))
        self.drain()
        self.drain(True)
        self.call.assert_not_called()
        self.assertFalse(project_briefs.batch(self.queue))
        self.assertTrue(self.items())
        self.assertEqual(self.store.read(self.writer, cases[0]["id"])["body"], "开发已完成。")

    def test_branch_identity_and_revocation(self):
        self.mode("managed")
        for branch in ("Main", "main"):
            self.save("交接", "回归测试通过。", record=dict(topic="新城", branch=branch))
        self.save("另一个项目的进展", "测试通过。", self.key("a", "unbound"))
        self.save("无关项目的开发", "已实现导出。", self.other)
        self.drain()
        self.assertEqual({i["branch"] for i in self.items()}, {"Main", "main"})
        self.assertTrue(all(len(i["evidence"]) == 1 for i in self.items()))
        with self.store.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (self.writer["id"],))
        self.drain(True)
        self.call.assert_not_called()
        self.assertFalse(self.items())

    def test_pre_dispatch_retry_and_no_repeat_on_uncertain_delivery(self):
        self.mode("managed")
        self.save("青枫项目的开发", "开发已完成。")
        self.drain()
        with patch("agent_policy.admit", side_effect=agent_ledger.BudgetExceeded):
            self.drain(True)
        self.call.assert_not_called()
        with self.store.db(True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM agent_ledger").fetchone()[0], 0)
            db.execute("UPDATE managed_tasks SET due=0 WHERE reason='budget'")
        self.call.side_effect = agent_models.CallError("timeout")
        self.drain(True)
        self.mode("managed")
        self.drain()
        self.drain(True)
        self.assertEqual(self.call.call_count, 1)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM agent_ledger").fetchone()[0], 1)

    def test_local_and_unverified_sources(self):
        self.mode("local")
        self.save("青枫项目的开发", "开发已完成。")
        self.save("新城项目的开发", "已通过测试。", self.admin)
        self.drain()
        self.drain(True)
        self.assertEqual([g["topic"] for g in self.items()], ["青枫"])
        self.call.assert_not_called()
        self.mode("paused")
        self.assertFalse(self.items())

    def test_unsent_configuration_error_releases_only_unspent_hold(self):
        self.mode("managed")
        self.save("青枫项目的开发", "开发已完成。")
        self.drain()
        self.call.side_effect = agent_models.CallError("unavailable")
        self.drain(True)
        with self.store.db(True) as db:
            self.assertFalse(db.execute("SELECT 1 FROM agent_ledger").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM agent_dispatch").fetchone())
            db.execute("UPDATE managed_tasks SET due=0 WHERE reason='unavailable'")
        self.call.side_effect = self.reply
        self.drain(True)
        with self.store.db(True) as db:
            row, = db.execute("SELECT * FROM agent_ledger")
            self.assertEqual(row["status"], "ok")
            self.assertFalse(managed_evidence.release_unsent(db, self.who, row["job"], row["provider"]))
        self.assertEqual(self.call.call_count, 2)

    def test_legacy_trigger_upgrade_and_portable_restore(self):
        from pathlib import Path
        import tempfile
        from memory import Store
        import snapshots
        from test_store import Stub

        with self.store.db(True) as db:
            db.execute("DROP TRIGGER brief_stop")
            db.execute("""CREATE TRIGGER brief_stop AFTER DELETE ON discovery_spaces BEGIN
                DELETE FROM project_briefs WHERE project=OLD.project AND owner=OLD.owner;
                END""")
            db.execute("INSERT INTO discovery_spaces VALUES(?,?)", self.who)
            db.execute("""INSERT INTO project_briefs(project,owner,topic,provider,binding,updated)
                VALUES('lab','a','琥珀','flash','fixture','now')""")
        Store(self.store.root, Stub())
        self.off()
        with self.store.db(True) as db:
            self.assertEqual(project_briefs.record(db, self.who, "琥珀")["provider"], "flash")
            db.execute("DELETE FROM discovery_spaces")
            self.assertEqual(project_briefs.record(db, self.who, "青枫")["state"], "off")
            self.assertIsNone(project_briefs.record(db, self.who, "琥珀"))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        info = snapshots.backup(self.store, root / "snapshot")
        self.assertEqual(snapshots.restore(root / "snapshot", root / "restored", Stub()), info)
        with Store(root / "restored", Stub()).db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM project_briefs").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM clients").fetchone())

    def test_two_existing_routes_keep_model_and_uncertain_pages_do_not_repeat(self):
        self.mode("managed")
        with self.store.db(True) as db:
            db.execute("INSERT INTO discovery_spaces VALUES(?,?)", self.who)
        routes = {"青枫": "flash", "琥珀": "astra"}
        for topic in routes:
            self.save(topic + "项目的开发", topic + "项目已实现导出。")
        project_discovery.tick(self.store)

        def enable():
            with self.store.db(True) as db:
                db.execute("UPDATE discovery_index SET decision='accept'")
                view = project_discovery.overview(db, self.admin, self.store.encoder, PROVIDERS)
                for topic, provider in routes.items():
                    cmd = project_discovery.Action(op="brief_on", topic=topic, provider=provider)
                    project_briefs.configure(db, self.who, view, cmd, PROVIDERS)
        enable()
        self.drain()
        self.drain(True)
        self.call.assert_not_called()
        self.call.side_effect = agent_models.CallError("timeout")
        self.assertTrue(project_briefs.batch(self.queue))
        self.assertTrue(project_briefs.batch(self.queue))
        enable()
        self.assertFalse(project_briefs.batch(self.queue))
        self.off()
        enable()
        self.assertFalse(project_briefs.batch(self.queue))
        self.assertCountEqual([call.args[0] for call in self.call.call_args_list], ["flash", "astra"])
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM agent_ledger").fetchone()[0], 2)
            for topic, provider in routes.items():
                self.assertEqual(project_briefs.record(db, self.who, topic)["provider"], provider)

    def test_learning_correction_projects_only_latest_receipt(self):
        import time
        import learn_store
        import learn_worker
        from memory import digest

        self.mode("managed")
        for revision, text in enumerate(("我确认星云项目先在甲机试运行。",
                                         "星云项目试运行改在乙机，甲机方案作废。"), 1):
            event = learn_store.Delivery(event_id=digest(text), occurred_at=int(time.time()),
                                        channel="hermes", items=[dict(origin="user", snippet=text)])
            learn_store.enqueue(self.queue, self.writer, event, self.proof)
            self.assertTrue(learn_worker.batch(self.queue, False))
            self.drain()
            handoff, = self.items()
            ref, = handoff["evidence"]
            self.assertEqual((ref["stage"], ref["revision"]), ("decided", revision))
            self.assertIn("甲机" if revision == 1 else "乙机", ref["quote"])
        self.drain(True)
        self.assertEqual(self.call.call_count, 1)
        self.assertEqual(self.call.call_args.args[0], "astra")
        self.assertNotIn("甲机", self.call.call_args.args[2]["text"])

    def test_paired_devices_without_cloud_grants(self):
        import time
        import learn_store
        import learn_worker
        from memory import digest

        self.mode("managed")
        other_device = self.key("a", "Codex")
        proof = "8" * 64
        with self.store.db(True) as db:
            db.execute("UPDATE automation_modes SET providers='{}',sources='{}'")
            learn_store.bind(db, self.who, other_device["id"], True, "codex", "Desk B")
            learn_store.pin(db, self.who, other_device["id"], proof)

        def send(writer, channel, key, text):
            event = learn_store.Delivery(event_id=digest(text), occurred_at=int(time.time()),
                                        channel=channel, items=[dict(origin="user", snippet=text)])
            self.assertEqual(learn_store.enqueue(self.queue, writer, event, key)["accepted"], 1)
            self.assertTrue(learn_worker.batch(self.queue, False))
            self.drain()
            self.drain(True)
            group, = self.items()
            self.assertEqual(group["topic"], "青枫")
            ref, = group["evidence"]
            self.assertEqual(ref["stage"], "decided")
            return ref

        first = send(self.writer, "hermes", self.proof, "我确认青枫项目先在甲机试运行。")
        self.assertEqual((first["revision"], first["quote"]), (1, "青枫项目的试运行位置为甲机"))
        self.assertEqual(send(other_device, "codex", proof, "试运行改在乙机，甲机方案作废。"), first)
        second = send(other_device, "codex", proof, "青枫项目试运行改在乙机，甲机方案作废。")
        self.assertEqual((second["note"], second["revision"], second["quote"]),
                         (first["note"], 2, "青枫项目的试运行位置为乙机"))
        self.call.assert_not_called()
        with self.store.db(True) as db:
            self.assertFalse(db.execute("SELECT 1 FROM agent_ledger").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM managed_tasks WHERE provider!='local'").fetchone())
            self.assertFalse(managed.handoffs(db, ("lab", "b")))
            learn_store.pin(db, self.who, other_device["id"], "7" * 64)
        self.assertFalse(self.items())

    def test_only_local_grant_and_live_binding_qualify(self):
        self.mode("managed")
        with self.store.db(True) as db:
            db.execute("UPDATE automation_modes SET sources='{}'")
        self.save("青枫项目的进展", "已实现导出。")
        self.save("琥珀项目的进展", "账户密码需要更新。")
        self.save("星云项目的进展", "已实现导出。", self.key("a", "unpaired"))
        self.save("进度", "试运行改在乙机，甲机方案作废。")
        self.drain()
        self.drain(True)
        self.call.assert_not_called()
        self.assertEqual([g["topic"] for g in self.items()], ["青枫"])
        with self.store.db(True) as db:
            db.execute("UPDATE learn_settings SET enabled=0")
        self.assertFalse(self.items())

    def test_repair_during_analysis_cannot_inherit_handoff(self):
        import automation_policy

        self.mode("managed")
        paired = automation_policy.paired
        neighbor = managed_evidence.neighbor
        changed = False

        def rotate(*args):
            nonlocal changed
            changed = True
            return neighbor(*args)

        def binding(*args):
            return "replacement" if changed else paired(*args)

        self.save("青枫项目的进展", "已实现导出。")
        with patch.object(managed_evidence, "neighbor", rotate), patch.object(automation_policy, "paired", binding):
            self.drain()
            self.assertTrue(changed)
            self.assertFalse(self.items())
        with self.store.db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM managed_tasks WHERE route='handoff'").fetchone())

    def test_pairing_after_revision_does_not_enable_queued_writer_event(self):
        import learn_store

        self.mode("managed")
        writer = self.key("a", "Codex")
        self.save("青枫项目的进展", "已实现导出。", writer)
        with self.store.db(True) as db:
            learn_store.bind(db, self.who, writer["id"], True, "codex", "Desk B")
            with patch.object(learn_store, "stamp", return_value="2099-01-01T00:00:00.000+00:00"):
                learn_store.pin(db, self.who, writer["id"], "8" * 64)
        self.drain()
        self.assertFalse(self.items())
