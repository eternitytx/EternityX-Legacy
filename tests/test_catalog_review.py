"""Synthetic owner and real local queue only."""
from unittest import TestCase

import catalog_review
import managed_learning as managed
import test_managed_learning as fixture


class CatalogReview(TestCase):
    who = fixture.ManagedLearning.who
    proof = fixture.ManagedLearning.proof
    for name in ("setUp", "mode", "save", "key", "drain", "reply"):
        locals()[name] = getattr(fixture.ManagedLearning, name)

    def test_only_live_unresolved_risks_hold_private_filing(self):
        self.mode("local")
        first = self.save("部署地点", "海蓝服务部署在甲机。")
        copy = self.save("运行节点", "海蓝服务运行在甲机。")
        self.drain()
        check = catalog_review.disposition
        with self.store.db(True) as db:
            self.assertIn("重复", check(db, self.who, first)["reason"])
            self.assertIsNone(check(db, ("lab", "b"), first))
            job, = managed.suggestions(db, self.who, self.queue)["items"]
            managed.review(db, self.who, self.queue, job["job"], "reject")
            self.assertIsNone(check(db, self.who, copy))

        a = self.save("端口配置", "山茶服务端口为7201。")
        b = self.save("运行设置", "山茶服务端口为7301。")
        self.drain()
        mixed = self.save("青枫项目的验收", "海蓝项目必须复测。")
        with self.store.db() as db:
            self.assertIn("冲突", check(db, self.who, a)["reason"])
            result = check(db, self.who, mixed)
            self.assertEqual((result["bucket"], result["topic"]), ("review", ""))
        self.save("运行设置", "等待核对。", self.admin, id=b["id"], revision=1)
        with self.store.db(True) as db:
            self.assertIsNone(check(db, self.who, a))
            db.execute("UPDATE learn_installations SET paused=1")
            self.assertIsNone(check(db, self.who, mixed))
        self.call.assert_not_called()
