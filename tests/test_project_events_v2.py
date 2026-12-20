"""Cross-component coverage. Runs with the S/L/P integration, without networking."""
import importlib.util
import unittest

import project_discovery as discovery


@unittest.skipUnless(importlib.util.find_spec("managed_learning"), "Requires S/L/P event schema")
class IntegratedProjectLinks(unittest.TestCase):
    def test_local_pair_live_rejection_and_event_dependencies(self):
        import managed_learning
        from test_managed_learning import ManagedLearning

        local = ManagedLearning()
        self.addCleanup(local.doCleanups)
        local.setUp()
        local.mode("local")
        with local.store.db(True) as db:
            db.execute("INSERT INTO discovery_spaces VALUES (?,?)", local.who)
        anchor = local.save("星云项目", "星云项目本轮要核对客户服务的访问情况。", local.admin)
        peer = local.save("回归记录", "本轮要核对客户服务的访问情况。", local.admin)
        discovery.tick(local.store)
        local.drain()
        with local.store.db(True) as db:
            def links():
                group, = discovery.groups(db, local.admin, local.store.encoder)
                return {r["id"]: r for r in group["links"]}

            proposal = links()[peer["id"]]
            self.assertEqual(proposal["state"], "pending")
            self.assertEqual(proposal["support"]["id"], anchor["id"])
            stream = discovery.affected(db, local.admin)
            self.assertEqual(stream["items"][0]["dependencies"], [peer["id"]])
            self.assertFalse(discovery.affected(db, local.admin, stream["cursor"])["items"])
            self.assertFalse(discovery.affected(db, local.other)["items"])
            job, = db.execute("SELECT job FROM managed_tasks WHERE route='related'").fetchone()
            managed_learning.review(db, local.who, local.queue, job, "accept")
            self.assertEqual(links()[peer["id"]]["state"], "pending")
            managed_learning.review(db, local.who, local.queue, job, "undo")
            self.assertNotIn(peer["id"], links())
            self.assertEqual(db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0], 2)
        local.call.assert_not_called()

    def test_learning_correction_undo_and_restore_update_handoff(self):
        import time

        import handoff
        import learn_api
        import learn_store
        import learn_worker
        from memory import digest
        from test_managed_learning import ManagedLearning

        local = ManagedLearning()
        self.addCleanup(local.doCleanups)
        local.setUp()
        codex = local.key("a", "Codex")
        proof = "8" * 64
        with local.store.db(True) as db:
            learn_store.bind(db, local.who, codex["id"], True, "codex", "Desk B")
            learn_store.pin(db, local.who, codex["id"], proof)
            db.execute("INSERT INTO discovery_spaces VALUES (?,?)", local.who)
        local.mode("local")

        def send(writer, channel, key, message):
            event = learn_store.Delivery(event_id=digest(message), occurred_at=int(time.time()), channel=channel,
                items=[dict(origin="user", snippet=message)])
            self.assertEqual(learn_store.enqueue(local.queue, writer, event, key)["accepted"], 1)
            self.assertTrue(learn_worker.batch(local.queue, False))
            local.drain()

        def check(reader, revision, value):
            discovery.tick(local.store)
            data = handoff.collect(local.store, reader, handoff.Request(topic="星云"))
            self.assertEqual(data["release"], "unknown")
            self.assertIn("尚无上线证据", data["text"])
            row, = data["items"]
            self.assertEqual((row["stage"], row["revision"]), ("decided", revision))
            self.assertEqual(row["evidence"], "星云项目的试运行位置为" + value)
            if revision <= 2:
                self.assertEqual(row["certainty"], "confirmed")

        send(local.writer, "hermes", local.proof, "我确认星云项目先在甲机试运行。")
        check(codex, 1, "甲机")
        send(codex, "codex", proof, "星云项目试运行改在乙机，甲机方案作废。")
        check(local.writer, 2, "乙机")
        with local.store.db() as db:
            change, = db.execute("SELECT id FROM learn_events WHERE status='updated'").fetchone()
        for op, revision, place in (("undo", 3, "甲机"), ("restore", 4, "乙机")):
            with local.store.db() as db:
                version = learn_store.settings(db, local.who)["version"]
            learn_api.manage(local.queue, local.admin, learn_api.Review(op=op, ids=[change], version=version))
            check(local.writer, revision, place)
        with local.store.db() as db:
            events = discovery.affected(db, local.admin)["items"]
            self.assertEqual([event["current"] for event in events], [False, False, False, True])
            self.assertEqual([event["action"] for event in events], ["add", "update", "undo", "restore"])
        local.call.assert_not_called()
