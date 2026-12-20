"""Opted-in daily reading. The model seam sees synthetic notes only."""
import json
from unittest import TestCase

import agent_models
import agent_queue
import agent_tools
import astra_daily as daily
import daily_full
import managed_learning as managed
import snapshots
import test_astra_daily as old
from test_agent_pipeline import USAGE, PROVIDERS


class DailyReading(TestCase):
    for name in ("setUp","who","proof","mode","save","key","configure","info"):
        locals()[name] = getattr(old.Daily,name)

    def reply(self,provider,model,message):
        self.assertEqual((provider,model.model),("astra",agent_tools.ASTRA))
        rows = json.loads(message["text"])["rows"]
        pairs = [] if len(rows)<2 else [dict(kind="theme",left=1,a=1,right=2,b=1)]
        return agent_models.Reply(dict(pairs=pairs),USAGE,model.model)

    def enable(self):
        self.configure()
        self.assertFalse(self.info()["full_read"])
        with self.store.db(True) as db:
            for first in (True,False):
                self.assertEqual(daily_full.authorize(db,self.who,self.queue,now=old.at(4)),first)
            self.assertFalse(daily_full.access(db,("lab","b"),self.queue))
        self.assertTrue(self.info()["full_read"])

    def tick(self,when=old.at(5)):
        for _ in range(100):
            if not daily.tick(self.queue,now=when):
                return
        self.fail("calendar did not finish")

    def seed(self,actor=None):
        self.mode("managed")
        self.save("阿尔法","流动展览的入场凭证统一采用双色印章。",actor)
        self.save("次月复盘","海报排版应在印刷前校对字体缺失。",actor)
        self.save("旁观者","不得越过别人的私人记录。",self.other)

    def test_full_day_without_neighbor_filter_and_reversible_evidence(self):
        self.seed(self.admin)
        self.configure()
        self.tick()
        self.assertEqual(self.info()["recent"][0]["jobs"],0)
        self.enable()
        self.tick()
        self.assertEqual(self.info()["recent"][0]["full"]["delivered"],0)
        self.assertTrue(managed.batch(self.queue,True))
        recent,=self.info()["recent"]
        self.assertEqual(recent["full"],dict(delivered=2,masked=0,blocked=0,batches=1,completed=1,
                                             proposals=1,overview=True))
        self.assertEqual((recent["calls"],recent["tokens"]),(1,USAGE["total_tokens"]))
        wire = self.call.call_args.args[2]["text"]
        self.assertIn("双色印章",wire)
        self.assertIn("字体缺失",wire)
        self.assertNotIn("旁观者",wire)
        self.assertNotIn(self.writer["id"],wire)
        self.queue=agent_queue.Queue(self.store,None,providers=PROVIDERS)
        self.tick()
        self.assertFalse(managed.batch(self.queue,True))
        with self.store.db(True) as db:
            card,=managed.suggestions(db,self.who,self.queue)["items"]
            self.assertEqual(card["route"],"daily_theme")
            self.assertIn("双色印章",str(card["suggestions"]))
            for op in ("accept","undo"):
                managed.review(db,self.who,self.queue,card["job"],op)
            self.assertFalse(managed.suggestions(db,self.who,self.queue)["items"])
            for table in ("astra_daily_access","astra_daily_books","managed_tasks"):
                self.assertNotIn("双色印章",str(list(map(tuple,db.execute("SELECT * FROM "+table)))))
        snapshots.backup(self.store,self.store.root/"portable")
        self.configure(enabled=False)
        self.configure()
        self.assertFalse(self.info()["full_read"])

    def test_revocation_hides_return_but_accounts_usage(self):
        self.seed()
        self.enable()
        self.tick()
        def cancel(*args):
            self.configure(enabled=False)
            return self.reply(*args)
        self.call.side_effect=cancel
        self.assertTrue(managed.batch(self.queue,True))
        self.assertFalse(self.info()["full_read"])
        run=self.info()["recent"][0]
        self.assertEqual((run["full"]["delivered"],run["calls"]),(0,1))
        with self.store.db() as db:
            self.assertFalse(managed.suggestions(db,self.who,self.queue)["items"])

    def test_local_only_preempts_delivery(self):
        self.seed()
        self.enable()
        self.tick()
        with self.store.db(True) as db:
            import agent_policy
            uid,rev=db.execute("SELECT id,revision FROM notes WHERE owner='a' LIMIT 1").fetchone()
            agent_policy.protect(db,self.who,agent_policy.Private(op="private",note=uid,revision=rev,enabled=True))
        managed.batch(self.queue,True)
        self.call.assert_not_called()
        self.assertEqual(self.info()["recent"][0]["full"]["delivered"],0)

    def test_complete_pages_and_index_repeat_only_on_new_day(self):
        self.mode("managed")
        for i in range(34):
            self.save("展览海报"+str(i),f"展览计划第{i}组的字体需要提前整理。",self.admin)
        self.enable()
        for d in (17,18):
            self.tick(old.at(5,d))
            for _ in range(3):
                self.assertTrue(managed.batch(self.queue,True))
            self.assertFalse(managed.batch(self.queue,True))
            report=self.info()["recent"][0]
            self.assertEqual((report["calls"],report["full"]["delivered"],report["full"]["overview"]),(3,34,True))
            rows = [json.loads(c.args[2]["text"]) for c in self.call.call_args_list[-3:]]
            self.assertEqual([len(r["rows"]) for r in rows],[32,2,34])
            self.assertEqual([r["overview"] for r in rows],[False,False,True])
        self.assertEqual(self.info()["recent"][0]["full"]["proposals"],0)
