"""Owner-reviewed projections in synthetic, offline stores."""
import json
import unittest

import agent_policy
import evolution
import managed_learning as managed
import project_discovery as discovery


class ReviewedEffects(unittest.TestCase):
    def setUp(self):
        from test_managed_learning import ManagedLearning

        self.t = ManagedLearning()
        self.addCleanup(self.t.doCleanups)
        self.t.setUp()

    def effects(self, db, **kwargs):
        return evolution.reviewed(db, self.t.admin, self.t.queue, **kwargs)

    def graph(self, db, op="overview"):
        return evolution.handle(db, self.t.admin, {"op": "evolution." + op}, queue=self.t.queue)

    def review(self, db, job, op="accept"):
        managed.review(db, self.t.who, self.t.queue, job, op)

    def test_local_pair_is_visible_and_reversible_without_expanding_retrieval(self):
        t = self.t
        t.mode("local")
        other = t.key("b", "Studio", "studio")
        with t.store.db(True) as db:
            db.execute("INSERT INTO discovery_spaces VALUES (?,?)", t.who)
        a = t.save("星云项目", "星云项目本轮要核对客户服务的访问情况。", t.admin)
        b = t.save("回归记录", "本轮要核对客户服务的访问情况。", t.admin)
        discovery.tick(t.store)
        t.drain()
        with t.store.db(True) as db:
            def group():
                result, = discovery.overview(db, t.admin, t.store.encoder, {}, queue=t.queue)["groups"]
                return result

            job, = db.execute("SELECT job FROM managed_tasks WHERE route='related'").fetchone()
            self.assertFalse(self.effects(db))
            db.execute("SAVEPOINT quiet")
            db.execute("UPDATE managed_tasks SET state='done',findings='[]' WHERE job=?", (job,))
            self.assertFalse(self.effects(db))
            self.assertEqual({r["id"]: r["state"] for r in group()["links"]}[b["id"]], "pending")
            db.execute("ROLLBACK TO quiet")
            self.review(db, job, "reject")
            self.assertFalse(self.effects(db))
            self.assertNotIn(b["id"], [r["id"] for r in group()["links"]])
            db.execute("ROLLBACK TO quiet")
            self.review(db, job)
            effect = self.effects(db, jobs=[job])[job]
            self.assertFalse(self.effects(db, jobs=[]))
            self.assertEqual(effect["effect"], "relation")
            self.assertNotIn(a["body"], json.dumps(effect, ensure_ascii=False))
            self.assertEqual({(r["id"], r["revision"]) for r in effect["refs"]}, {(a["id"], 1), (b["id"], 1)})
            self.assertEqual(group()["reviewed"], [effect])
            self.assertEqual(group()["active"], 0)
            for actor in (t.writer, other, dict(t.admin, id=t.writer["id"]), dict(t.admin, private=False)):
                self.assertFalse(evolution.reviewed(db, actor, t.queue))
            view = self.graph(db, "scan")
            edge, = [e for e in view["edges"] if e["kind"] == "reviewed_relation"]
            self.assertEqual((edge["status"], edge["trust"], edge["job"]), ("accepted", "unverified", job))
            self.assertEqual(view["reviewed"], [effect])
            self.assertFalse(evolution.neighbors(db, t.admin, [a["id"]]))
            self.assertFalse(db.execute("SELECT 1 FROM evolution_edges WHERE kind='reviewed_relation'").fetchone())
            db.execute("SAVEPOINT exclude")
            db.execute("UPDATE discovery_index SET decision='reject' WHERE note=?", (b["id"],))
            self.assertFalse(self.effects(db))
            db.execute("ROLLBACK TO exclude")
            self.review(db, job, "undo")
            self.assertFalse(self.graph(db)["reviewed"])
            self.assertFalse(group()["reviewed"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0], 2)
        t.call.assert_not_called()

    def test_duplicate_is_not_a_merge(self):
        t = self.t
        t.mode("local")
        t.save("初稿", "测试完成后需核对客户回执。", t.admin)
        t.save("副本", "测试完成后需核对客户回执。", t.admin)
        t.drain()
        with t.store.db(True) as db:
            job, = db.execute("SELECT job FROM managed_tasks WHERE route='duplicate'").fetchone()
            self.review(db, job)
            view = self.graph(db)
            self.assertEqual(len(view["items"]), 2)
            self.assertEqual(view["reviewed"][0]["categories"], ["duplicate"])
            self.assertFalse(any(r["state"] == "superseded" for r in view["items"]))
        t.call.assert_not_called()

    def test_local_classification_is_a_label_with_live_source_permissions(self):
        t = self.t
        t.mode("local")
        item = t.save("格式", "试做记录。偏好：正文使用中文。")
        t.drain()
        uid = item["id"]
        with t.store.db(True) as db:
            job, = db.execute("SELECT job FROM managed_tasks WHERE state='pending'").fetchone()
            self.review(db, job)
            effect = self.effects(db)[job]
            self.assertEqual(effect["categories"], ["preference"])
            self.assertEqual(effect["effect"], "classification")
            ref, = effect["refs"]
            self.assertEqual(item["body"][ref["start"]:ref["stop"]], "偏好：正文使用中文")
            self.assertEqual(self.graph(db)["items"][0]["classifications"], [effect])
            db.execute("SAVEPOINT guard")
            db.execute("INSERT INTO atlas_entries VALUES(?,?,?,?,?,?,?)",
                       (*t.who, uid, 1, "", json.dumps([["x", "X"]]), ""))
            db.execute("INSERT INTO atlas_labels VALUES(?,?,?,?,1)", (*t.who, "x", "X"))
            self.assertFalse(self.effects(db))
            db.execute("ROLLBACK TO guard")
            evolution.handle(db, t.admin, dict(op="evolution.layer", id=uid, revision=1, layer="L0"))
            self.assertFalse(self.effects(db))
            db.execute("ROLLBACK TO guard")
            agent_policy.protect(db, t.who, agent_policy.Private(op="private", note=uid, revision=1, enabled=True))
            self.assertFalse(self.effects(db))
            db.execute("ROLLBACK TO guard")
            db.execute("DELETE FROM clients WHERE id=?", (t.writer["id"],))
            self.assertFalse(self.effects(db))
            db.execute("ROLLBACK TO guard")
            db.execute("UPDATE automation_modes SET mode='paused'")
            self.assertFalse(self.effects(db))
            db.execute("ROLLBACK TO guard")
            self.assertEqual(self.effects(db)[job], effect)
            self.assertEqual(db.execute("SELECT kind,revision FROM notes WHERE id=?", (uid,)).fetchone()[:],
                             (item["kind"], 1))
        t.save("格式", "本次另有要求。", t.admin, id=uid, revision=1)
        with t.store.db() as db:
            self.assertFalse(self.effects(db))
        t.call.assert_not_called()

    def test_mocked_cloud_classification_requires_live_grant_and_no_new_calls(self):
        t = self.t
        t.mode("managed")
        item = t.save("周报风格", "周报正文需要列出实际进度。")
        t.drain()
        t.drain(True)
        with t.store.db(True) as db:
            job, = db.execute("SELECT job FROM managed_tasks WHERE provider='flash'").fetchone()
            self.review(db, job)
            effect = self.effects(db)[job]
            self.assertEqual(effect["effect"], "classification")
            self.assertEqual(effect["refs"][0]["id"], item["id"])
            self.assertFalse(evolution.reviewed(db, t.admin))
            db.execute("UPDATE automation_modes SET providers='{}'")
            self.assertFalse(self.graph(db)["reviewed"])
        self.assertEqual(t.call.call_count, 1)

    def test_mocked_cloud_conflict_does_not_resolve_either_claim(self):
        t = self.t
        t.mode("managed")
        t.save("数据汇总服务甲", "数据汇总服务已发布。")
        t.save("数据汇总服务乙", "数据汇总服务未发布。")
        t.drain()
        t.drain(True)
        with t.store.db(True) as db:
            before = self.graph(db)
            job, = db.execute("SELECT job FROM managed_tasks WHERE provider='astra'").fetchone()
            self.review(db, job)
            after = self.graph(db)
            effect, = after["reviewed"]
            self.assertEqual((effect["effect"], effect["provider"]), ("relation", "astra"))
            self.assertEqual(len(effect["refs"]), 2)
            self.assertEqual(before["conflicts"], after["conflicts"])
            self.assertEqual(before["items"], after["items"])
            self.review(db, job, "undo")
            self.assertEqual(self.graph(db), before)
        self.assertEqual(t.call.call_count, 1)
