"""Synthetic model grants, receipts, managed workers and independent settings."""
import json
import time
import unittest
from unittest.mock import patch

import agent_config
import agent_models as models
import agent_queue
import agent_tools
import automation_api as api
from assist import Assistant
import learn_store
import learn_worker
import managed_learning as managed
from memory import digest
import model_roles
import sota_review
import test_daily_full as fixtures
import test_managed_learning


class Roles(unittest.TestCase):
    for name in ("setUp","who","proof","mode","save","key","configure","info",
                 "enable","tick","seed","reply"):
        locals()[name] = getattr(fixtures.DailyReading,name)
    drain = test_managed_learning.ManagedLearning.drain

    def settings(self):
        with self.store.db() as db:
            return api.settings(db,self.queue,self.who)

    def select(self,role,slot):
        with self.store.db() as db:
            generation = api.policy.generation(db,self.who)
        cmd = api.ModelRole(op="model_role",slot=slot,role=role,consent=True,
                            generation=generation,settings_version=self.settings()["settings_version"])
        self.assertEqual(api.manage(self.queue,self.admin,cmd)["status"],"ok")
        return cmd

    def test_flash_independent_after_restart_and_other_space(self):
        self.mode("managed")
        cmd=self.select("flash","astra")
        with self.assertRaises(api.records.Stale):
            api.manage(self.queue,self.admin,cmd)
        self.queue=agent_queue.Queue(self.store,None,providers=fixtures.PROVIDERS)
        with self.store.db() as db:
            self.assertEqual(model_roles.selected(db,self.who,self.queue,"flash").model,agent_tools.ASTRA)
            self.assertEqual(model_roles.selected(db,("lab","b"),self.queue,"flash").model,agent_tools.FLASH)
        self.assertEqual(self.settings()["sota"]["slot"],"astra")
        self.select("flash","flash")
        self.assertNotIn("recall-key:",json.dumps(self.settings()["roles"]))

    def test_real_flash_worker_cross_protocol(self):
        self.mode("managed")
        self.select("flash","astra")
        event=learn_store.Delivery(event_id=digest("one"),occurred_at=int(time.time()),channel="hermes",
            items=[dict(origin="user",snippet="默认用中文输出周报。")])
        learn_store.enqueue(self.queue,self.writer,event,self.proof)
        self.assertTrue(learn_worker.batch(self.queue,False))
        self.drain()
        with self.assertRaises(api.records.Stale):
            self.select("flash","flash")
        def send(wire,model,make_body,**kw):
            self.assertEqual(wire,"astra")
            self.assertEqual(model.model,agent_tools.ASTRA)
            body=make_body()
            self.assertFalse(body["store"])
            self.assertIn("input",body)
            return models.Reply({"proposals":[]},fixtures.USAGE,model.model)
        with patch.object(models,"_send",side_effect=send) as call:
            self.drain(True)
            self.assertEqual(call.call_count,1)
        with self.store.db() as db:
            self.assertEqual(tuple(db.execute("SELECT provider,model FROM agent_ledger").fetchone()),
                             ("flash",agent_tools.ASTRA))

    def test_sota_chat_alias_receipt_survives_switch(self):
        self.seed(self.admin)
        self.enable()
        self.select("astra","flash")
        self.assertEqual(self.settings()["sota"]["slot"],"flash")
        self.assertEqual(self.settings()["roles"]["flash"]["slot"],"flash")
        self.tick()
        def send(wire,model,make_body,**kw):
            self.assertEqual(wire,"flash")
            self.assertEqual(model.model,agent_tools.FLASH)
            self.assertIn("pairs",make_body()["messages"][0]["content"])
            return models.Reply(dict(pairs=[dict(kind="theme",left=1,a=1,right=2,b=1)]),
                                fixtures.USAGE,models.VERSIONS["flash"][1])
        with patch.object(models,"_send",side_effect=send) as call:
            self.assertTrue(managed.batch(self.queue,True))
            self.assertEqual(call.call_count,1)
        self.assertEqual(self.info()["recent"][0]["full"]["completed"],1)
        self.select("astra","astra")
        with self.store.db() as db:
            item,=managed.suggestions(db,self.who,self.queue,bucket="automatic")["items"]
            self.assertEqual(item["model"],models.VERSIONS["flash"][1])

    def test_reject_unlisted_and_rotated(self):
        self.mode("managed")
        for bad in ("https://invalid.example","foreign","chat-unknown"):
            with self.assertRaises(api.records.Stale):
                self.select("flash",bad)
        key="chat-vendor/quick"
        self.queue.review_models={key:Assistant(agent_config.FLASH_URL,"vendor/quick","first")}
        self.select("flash",key)
        self.queue.review_models[key]=Assistant(agent_config.FLASH_URL,"vendor/quick","rotated")
        self.assertFalse(self.settings()["roles"]["flash"]["valid"])
        with self.store.db() as db,self.assertRaises(agent_tools.Obsolete):
            model_roles.selected(db,self.who,self.queue,"flash")
        self.select("flash",key)
        self.assertTrue(self.settings()["roles"]["flash"]["valid"])
        self.call.assert_not_called()
