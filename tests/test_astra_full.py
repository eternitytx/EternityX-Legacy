import json
from unittest import TestCase
import agent_models
import astra_full
import automation_existing
import automation_api
import memory_events
from test_agent_pipeline import USAGE
import test_existing_scope as history
import test_curator_cycle as fixture


class Full(TestCase):
    for name in ("setUp", "who", "proof", "mode", "save", "key", "capture", "view", "process"):
        locals()[name] = getattr(fixture.CuratorFlow, name)

    def reply(self, provider, model, msg):
        self.assertEqual(provider, "astra")
        row = json.loads(msg["text"])["1"]
        self.assertIn("原文", row["paragraphs"][0])
        self.assertNotIn("/tmp/", str(row))
        return agent_models.Reply({"1": dict(domain="客服与质检", role="规则", period="需复核",
                                              evidence=1, subject="质检")}, USAGE, model.model)

    def test_full(self):
        self.mode("managed")
        for suffix in ("", "仅限本地。", "密码：synthetic", "不要记忆。"):
            uid = history.ExistingScope.receipt(self)
            body = "原文：“质检标准”。归档 /tmp/test/a 。" + suffix
            with self.store.db(True) as db:
                db.execute("UPDATE notes SET body=? WHERE id=?", (body, uid))
                row = db.execute("SELECT * FROM notes WHERE id=?", (uid,)).fetchone()
                db.execute("UPDATE revisions SET record=? WHERE note=?", (json.dumps(dict(row)), uid))
                memory_events._backfill(db, self.who, row, False)
        with self.store.db(True) as db:
            automation_existing.bind(db, self.who, 1, automation_existing.verified(db, self.who))
        self.process()
        with self.store.db(True) as db:
            gen, groups, counts = astra_full.prepare(db, self.who, self.queue)
            self.assertEqual((sum(counts.values()),counts["masked"]), (4,1),counts)
            self.assertEqual(astra_full.enqueue(db, self.who, gen, groups), 1)
            self.assertEqual(astra_full.enqueue(db, self.who, gen, groups), 0)
        self.assertTrue(astra_full.batch(self.queue))
        def read():
            return automation_api.manage(self.queue,self.admin,automation_api.AstraFullPage(op="astra_full"))
        result = read()
        self.assertEqual(result["states"], {"done":1}, result)
        self.assertEqual(result["items"][0]["subject"], "质检")
        with self.store.db(True) as db:
            db.execute("DELETE FROM automation_existing")
        self.assertFalse(read()["items"])
        self.assertFalse(astra_full.batch(self.queue))
