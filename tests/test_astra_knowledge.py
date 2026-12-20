"""Actual queue / Studio integration, with synthetic receipts and a model test double."""
import json
from unittest import TestCase
from unittest.mock import patch

import agent_models
import astra_full
import astra_knowledge
import automation_api as api
import automation_existing
import curator
import history_review
import memory_events
import project_discovery
from test_agent_pipeline import USAGE
import test_curator_cycle as flow
import test_existing_scope as history
import test_history_document as documents


class Knowledge(TestCase):
    for name in ("setUp", "who", "proof", "mode", "save", "key", "capture", "view", "process", "page"):
        locals()[name] = getattr(flow.CuratorFlow, name)

    def reply(self, provider, model, msg):
        self.assertEqual(provider, "astra")
        result = {}
        for key, row in json.loads(msg["text"]).items():
            body = row["paragraphs"][0]
            result[key] = dict(domain="软件开发", role="决策" if "目标" in body else "进展",
                               period="阶段性", evidence=1, subject="青枫平台")
        return agent_models.Reply(result, USAGE, model.model)

    def seed(self, materials=None):
        self.mode("managed")
        ids = []
        materials = materials or (
            ("青枫平台 · 目标范围", "青枫平台的目标是减少反复登记。"),
            ("青枫平台 · 批量登记", "青枫平台已实现批量登记。"),
            ("青枫平台 · 测试记录", "青枫平台已通过登记功能测试。"),
        )
        for day, (title,body) in enumerate(materials, 1):
            uid = history.ExistingScope.receipt(self)
            ids.append(uid)
            with self.store.db(True) as db:
                db.execute("UPDATE notes SET body=?,title=?,kind='experience' WHERE id=?", (body,title,uid))
                row = db.execute("SELECT * FROM notes WHERE id=?", (uid,)).fetchone()
                db.execute("UPDATE revisions SET record=? WHERE note=?", (json.dumps(dict(row)),uid))
                db.execute("UPDATE sources SET title=?,source_date=?,category='experience' WHERE note_id=?",
                           (title,f"2026-06-{day:02d}",uid))
                self.store.index(db,dict(row))
                memory_events._backfill(db,self.who,row,False)
        with self.store.db(True) as db:
            db.execute("INSERT INTO discovery_spaces VALUES(?,?)", self.who)
            automation_existing.bind(db,self.who,1,automation_existing.verified(db,self.who))
        self.process()
        with self.store.db(True) as db:
            gen, groups, _ = astra_full.prepare(db,self.who,self.queue)
            self.assertTrue(astra_full.enqueue(db,self.who,gen,groups))
        while astra_full.batch(self.queue):
            pass
        self.call.reset_mock()
        return ids

    def drain(self):
        self.queue._astra_check = 0
        for _ in range(20):
            if not astra_knowledge.tick(self.queue):
                return
        self.fail("Local worker did not yield")

    def test_receipt_to_archive_to_exclusion_and_rebuild(self):
        ids = self.seed()
        self.drain()
        view = self.page(path=["知识分类","软件开发"])
        self.assertEqual(view["total"],3,view)
        self.assertEqual(self.page(query="青枫平台")["total"],3)
        self.assertEqual(self.page(query="无匹配分类")["total"],0)
        self.store._catalog_queue = self.queue
        for query in ("知识分类/软件开发", "项目档案/青枫平台"):
            self.assertEqual({n["id"] for n in self.store.search(self.writer,query)},set(ids))
            self.assertFalse(self.store.search(self.other,query))
            self.assertFalse(self.store.search(self.writer,query,branch="other"))
        self.assertEqual(self.page(group="青枫平台",state="linked",branch="other")["total"],0)
        archive, = view["profiles"]
        self.assertEqual((archive["name"],archive["historical"],archive["confirmed"]),("青枫平台",3,0))
        self.assertTrue(any(t["kind"]=="project" for t in view["evolution"]["timelines"]))
        self.assertNotIn("反复登记",str(self.queue._astra_indexes))
        with self.store.db() as db:
            db.execute("BEGIN")
            self.assertIsNone(astra_knowledge.current(db, ("lab","b"), self.queue))
            self.assertFalse(any(c.get("analysis") for c in curator.materialized(db,self.who)[0].values()))
            self.assertEqual(db.execute("SELECT count(*) FROM project_records").fetchone()[0],0)
            projects = project_discovery.overview(db,self.admin,self.store.encoder,{},queue=self.queue)
            self.assertIn(archive,projects["archives"])
        self.queue._astra_indexes.clear()
        self.assertTrue(self.page()["knowledge"]["building"])
        self.drain()
        self.assertEqual(self.page()["profiles"],view["profiles"])
        for op in ("catalog_exclude","catalog_restore"):
            api.manage(self.queue,self.admin,api.CatalogChange(op=op,note=ids[0],revision=1,generation=1))
            if op=="catalog_exclude":
                self.assertNotIn(ids[0],str(self.page()))
                self.assertFalse(self.store.search(self.writer,"项目档案/青枫平台"))
                hidden=api.manage(self.queue,self.admin,api.CatalogPage(op="catalog",bucket="excluded"))
                self.assertEqual([r["id"] for r in hidden["items"]],[ids[0]])
            self.process()
            self.drain()
        self.assertEqual(self.page()["knowledge"]["indexed"],3)
        self.call.assert_not_called()

    def test_studio_uses_only_prepared_references_and_rejects_concurrent_change(self):
        self.seed()
        self.drain()
        snapshot = self.queue._astra_indexes[self.who][1]
        stubs = snapshot["studio"][1][0]
        self.assertTrue(stubs)
        self.assertFalse(any({"title", "body", "record"} & c.keys() for c in stubs.values()))
        with patch.object(curator.history_index, "overlay", side_effect=AssertionError("foreground replay")):
            self.assertEqual(self.page()["total"], 3)
            self.assertEqual(self.view()["curator"]["knowledge"]["indexed"], 3)
        # A concurrent commit must be possible while local history is being
        # rebuilt. An answer invalidated under it cannot replace a fresh view.
        original = curator.prepare_studio
        def changed(db, who, queue, result):
            projection = original(db, who, queue, result)
            self.assertFalse(db.in_transaction)
            with self.store.db(True) as other:
                other.execute("UPDATE agent_dispatch SET returned_model='changed'")
            return projection
        self.queue._astra_indexes.clear()
        self.queue._astra_check = 0
        with patch.object(curator, "prepare_studio", side_effect=changed) as job:
            for _ in range(20):
                astra_knowledge.tick(self.queue)
                if job.called:
                    break
            job.assert_called_once()
        self.assertNotIn("studio", self.queue._astra_indexes[self.who][1])
        self.assertTrue(self.page()["knowledge"]["building"])
        self.assertFalse(self.page()["items"])
        self.call.assert_not_called()

    def test_stale_model_receipt_or_revoked_scope_withholds_dependent_output(self):
        self.seed()
        self.drain()
        self.assertTrue(self.page()["knowledge"]["indexed"])
        with self.store.db(True) as db:
            db.execute("UPDATE agent_dispatch SET returned_model='unexpected'")
        self.assertNotIn("evolution",self.page())
        self.drain()
        self.assertEqual(self.page()["knowledge"]["indexed"],0)
        self.mode("paused")
        self.assertNotIn("knowledge",self.page())
        self.call.assert_not_called()

    def test_one_time_receipt_is_never_an_external_lookup_grant(self):
        self.mode("managed")
        self.call.side_effect = lambda *args: documents.Incremental.reply(self,*args)
        uid = documents.Incremental.insert_history(self, "质检记录必须保留原始条件和否定词。\n口令：synthetic")
        with self.store.db(True) as db:
            automation_existing.bind(db,self.who,1,automation_existing.verified(db,self.who))
        self.process()
        with self.store.db(True) as db:
            plan = astra_full.owner_plan(db,self.who,self.queue)
            astra_full.authorize_owner(db,self.who,plan,approved_digest=history_review.digest(plan))
        self.assertTrue(astra_full.batch(self.queue))
        self.drain()
        page = self.page(path=["知识分类","客服与质检"])
        self.assertEqual([r["id"] for r in page["items"]],[uid])
        self.assertTrue(page["items"][0]["analysis"]["local_only"])
        self.assertNotIn("synthetic",str(page))
        self.store._catalog_queue = self.queue
        self.assertFalse(self.store.search(self.writer,"知识分类/客服与质检"))
        with self.store.db(True) as db:
            db.execute("DELETE FROM astra_owner_requests")
        self.assertFalse(self.page(path=["知识分类","客服与质检"])["items"])
        self.assertEqual(self.call.call_count,1)
