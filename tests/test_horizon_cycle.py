"""Incremental model work through real learning receipts, using only synthetic data."""
import json
from unittest import TestCase

import agent_models
import automation_api as api
import brain_loop
import horizon_loop
from test_agent_pipeline import USAGE
import test_brain_cycle as fixture


class LongPlan(TestCase):
    for name in ("setUp", "who", "proof", "mode", "save", "key", "capture", "view", "process", "page"):
        locals()[name] = getattr(fixture.BrainCycle, name)

    def reply(self, provider, model, msg):
        self.assertEqual(provider, "astra")
        data = json.loads(msg["text"])
        if "labels" in data:
            term = data["labels"].index("声场校准")+1
            answer = dict(action="file", sources=[1, 2], path=[term], goal="theme", focus=1,
                          next="close" if data["continuation"] else "watch")
        elif "plan" in data:
            answer = dict(decisions=[])
        else:
            answer = dict(action="decide", focus=1, goal="theme")
        return agent_models.Reply(answer, USAGE, model.model)

    def add(self, text):
        note = self.capture("记住，声场校准的" + text + "。")
        self.process()
        self.assertTrue(brain_loop.batch(self.queue))
        self.assertTrue(brain_loop.batch(self.queue))
        return note

    def test_sleep_until_new_batch_resume_once_and_withdraw(self):
        self.mode("managed")
        one = self.add("采样位置在中心点")
        self.add("误差记录保留两位小数")
        self.assertTrue(horizon_loop.scan(self.queue))
        self.assertTrue(horizon_loop.batch(self.queue))
        self.assertFalse(horizon_loop.scan(self.queue))
        self.assertEqual(self.view()["curator"]["horizon"]["watching"], 1)
        path = ["知识分类", "声场校准"]
        self.assertEqual(len(self.page(path=path)["items"]), 2)
        with self.store.db(True) as db:
            horizon_loop.recover(db)
        self.assertFalse(horizon_loop.batch(self.queue))
        self.add("频响曲线按月归档")
        self.assertTrue(horizon_loop.scan(self.queue))
        self.assertTrue(horizon_loop.batch(self.queue))
        self.assertFalse(horizon_loop.scan(self.queue))
        detail = self.page()
        self.assertEqual({p["depth"] for p in detail["agenda"]}, {0, 1})
        self.assertEqual(len(self.page(path=path)["items"]), 3)
        api.manage(self.queue, self.admin, api.CatalogChange(op="catalog_exclude", note=one["id"],
                   revision=1, generation=self.view()["generation"]))
        self.process()
        self.assertNotIn(one["id"], str(self.page()))
        self.assertEqual(self.call.call_count, 8)
