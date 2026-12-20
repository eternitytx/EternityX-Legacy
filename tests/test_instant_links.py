"""Real Store/Queue, synthetic owner and model; no external services."""
import json
import unittest

import agent_models
import agent_queue
import automation_hold
import draft_review
import instant_links
import keeper
import managed_learning as managed
import test_daily_full as full
import test_draft_review as drafts
from test_agent_pipeline import USAGE, PROVIDERS
import test_managed_learning


class Instant(unittest.TestCase):
    for name in ("who","proof","mode","save","key","configure","info","enable","tick"):
        locals()[name] = getattr(full.DailyReading,name)
    drain = test_managed_learning.ManagedLearning.drain
    receipt = drafts.DraftReview.receipt
    enqueue = drafts.DraftReview.enqueue

    def setUp(self):
        drafts.DraftReview.setUp(self)
        self.old = self.save("周报导出规范", "周报导出需要保留原始编号和统计周期。", self.admin)
        self.drain()
        self.call.side_effect = self.reply

    def on(self):
        with self.store.db(True) as db:
            instant_links.enable(db,self.who,self.queue)

    def create(self, actor=None, **kw):
        return self.save("周报导出流程", "生成周报导出文件前核对门店编号和统计周期。", actor or self.admin, **kw)

    def reply(self,provider,model,message):
        rows = json.loads(message["text"])["rows"]
        pairs = [dict(kind="supplement",left=1,a=1,right=2,b=1)] if len(rows)>1 else []
        if len(rows)>2:
            pairs.append(dict(kind="theme",left=2,a=1,right=3,b=1))
        return agent_models.Reply(dict(pairs=pairs),USAGE,model.model)

    def states(self):
        with self.store.db() as db:
            return [tuple(r) for r in db.execute("""SELECT state,reason FROM managed_tasks
                WHERE route='instant_map' ORDER BY rowid""")]

    def graph(self):
        data = keeper.command(self.queue,self.admin,{"op":"graph.snapshot"})
        return [e for e in data["edges"] if e["status"]=="automatic"]

    def test_immediate_no_calendar_restart_and_nightly_dedup(self):
        self.on()
        n = self.create()
        self.on()
        self.drain()
        self.assertEqual(self.states(),[("queued","instant_map")])
        self.call.assert_not_called()
        self.assertTrue(self.queue.wake[True].is_set())
        self.queue=agent_queue.Queue(self.store,None,providers=PROVIDERS)
        self.drain()
        self.drain(True)
        self.assertEqual(self.states(),[("done","review")])
        self.assertEqual(self.call.call_count,1)
        message=self.call.call_args.args[2]
        self.assertIn("入库关联",message["system"])
        self.assertEqual(json.loads(message["text"])["rows"]["1"]["title"],n["title"])
        self.assertEqual(len(self.graph()),1)
        self.assertEqual(self.info()["recent"],[])
        self.tick()
        self.drain(True)
        self.assertEqual(len(self.graph()),1)
        with self.store.db(True) as db:
            item,=managed.suggestions(db,self.who,self.queue,bucket="automatic")["items"]
            managed.review(db,self.who,self.queue,item["job"],"dismiss_link")
        self.assertFalse(self.graph())
        self.tick(full.old.at(5,18))
        self.drain(True)
        self.assertFalse(self.graph())

    def test_scope_and_one_focus(self):
        self.save("周报导出方法","周报导出统计周期以自然周为单位。",self.admin)
        self.save("周报导出别处","周报导出统计周期外部空间。",self.other)
        self.drain()
        self.on()
        self.create(status="draft")
        self.create(scope="shared")
        self.drain()
        self.assertFalse(self.states())
        n=self.create()
        self.drain()
        self.drain(True)
        self.assertEqual(len(self.graph()),1)
        self.assertIn(n["id"],(self.graph()[0]["source"],self.graph()[0]["target"]))
        self.assertNotIn("外部空间", self.call.call_args.args[2]["text"])

    def test_one_direction_per_batch(self):
        self.create(id=self.old["id"],revision=1,status="archived")
        self.drain()
        self.on()
        a = self.save("车辆保养记录", "车辆保养记录需要注明上次里程和更换日期。", self.admin)
        b = self.save("车辆保养提醒", "根据车辆保养记录的里程计算下次检查时间。", self.admin)
        self.drain()
        self.drain(True)
        self.assertEqual(len(self.graph()), 1)
        self.assertEqual(self.call.call_count, 1)
        rows = json.loads(self.call.call_args.args[2]["text"])["rows"]
        self.assertEqual([rows[k]["title"] for k in ("1","2")], [b["title"],a["title"]])

    def test_no_earlier_event_replay(self):
        self.create()
        self.on()
        self.drain()
        self.assertFalse(self.states())

    def test_pause_and_stale(self):
        self.on()
        n=self.create()
        self.drain()
        self.assertTrue(self.states())
        with self.store.db(True) as db:
            automation_hold.set_paused(db,self.who,daily=True,paused=True)
        self.drain(True)
        self.call.assert_not_called()
        self.assertEqual(self.states()[0][0],"queued")
        self.create(id=n["id"],revision=1,status="archived")
        with self.store.db(True) as db:
            automation_hold.set_paused(db,self.who,daily=True,paused=False)
        self.drain(True)
        self.call.assert_not_called()
        self.assertEqual(self.states()[0][0],"stale")

    def test_approved_receipt(self):
        self.on()
        self.call.side_effect=lambda provider,model,message:agent_models.Reply({"decision":"approve","reason":""},USAGE,model.model)
        p=self.receipt(title="周报导出筛选",body="希望新增周报导出文件的筛选功能。")
        self.assertEqual(self.enqueue(p),"approved")
        self.call.side_effect=self.reply
        self.drain()
        self.assertEqual(len(self.states()),1)
        self.drain(True)
        self.assertEqual(len(self.graph()),1)
        with self.store.db(True) as db:
            draft_review.configure(db,self.who,self.queue,False)
        self.assertFalse(self.graph())

    def test_revoke_before_dispatch(self):
        self.on()
        self.create()
        self.drain()
        self.configure(enabled=False)
        self.drain(True)
        self.call.assert_not_called()
        self.assertEqual(self.states()[0][0],"cancelled")
        with self.store.db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM instant_link_access").fetchall())
