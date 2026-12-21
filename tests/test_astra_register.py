"""A completed day, delegated decisions and the actual private Studio projection."""
import json
import unittest

import agent_models
import astra_register as register
import astra_decisions
import managed_learning
import project_discovery
import test_astra_decisions
import test_astra_daily
import test_daily_full
from test_agent_pipeline import USAGE


class Register(unittest.TestCase):
    for name in ("setUp", "who", "proof", "mode", "save", "key", "configure",
                 "info", "enable", "reply", "delegate"):
        locals()[name] = getattr(test_astra_decisions.Delegation, name)

    def start(self):
        self.delegate()
        with self.store.db(True) as db:
            db.execute("INSERT OR IGNORE INTO discovery_spaces VALUES(?,?)", self.who)
        self.save("项目：极光看板，目标", "极光看板需要分类展示库存变化。", self.admin)
        self.save("项目：极光看板，第一版", "已完成极光看板的库存筛选。", self.admin)
        self.save("项目：极光看板，其他成员", "私人记录不能出现在请求中。", self.other)

    def day(self, day):
        while project_discovery.tick(self.store):
            pass
        self.call.side_effect = lambda *a: test_daily_full.DailyReading.reply(self, *a)
        test_daily_full.DailyReading.tick(self, test_astra_daily.at(5, day))
        while managed_learning.batch(self.queue, True):
            pass
        self.call.reset_mock()
        self.call.side_effect = self.decide
        self.queue._projects_poll = 0

    def decide(self, provider, model, message):
        self.assertNotIn("私人记录", message["text"])
        self.assertEqual(json.loads(message["text"])[0]["name"], "极光看板")
        return agent_models.Reply({k: "进展" if "_" in k else "建档"
                                   for k in message["brain_schema"]["required"]}, USAGE, model.model)

    def read(self):
        with self.store.db() as db:
            return project_discovery.overview(db, self.admin, self.store.encoder, self.queue.providers,
                                              queue=self.queue)

    def test_daily(self):
        self.start()
        for day in (17, 18):
            self.day(day)
            self.assertTrue(register.tick(self.queue))
            self.assertTrue(register.tick(self.queue))
            self.assertFalse(register.tick(self.queue))
            self.assertEqual(self.call.call_count, 1)
            data = self.read()
            project, = data["auto_projects"]
            self.assertEqual(len(project["refs"]), day-15)
            self.assertEqual(sum(r["changed"] for r in project["refs"]), day-17)
            self.assertEqual(data["auto_status"]["state"], "done")
            if day == 17:
                self.save("项目：极光看板，交付", "极光看板报表导出已完成。", self.admin)
        with self.store.db(True) as db:
            db.execute("UPDATE discovery_index SET decision='reject' WHERE owner=?", (self.who[1],))
        self.assertFalse(self.read()["auto_projects"])

    def test_revocation(self):
        self.start()
        self.day(17)

        def revoke(*args):
            with self.store.db(True) as db:
                astra_decisions.configure(db, self.who, self.queue, False)
            return self.decide(*args)

        self.call.side_effect = revoke
        self.assertTrue(register.tick(self.queue))
        self.call.assert_called_once()
        self.assertNotIn("auto_status", self.read())
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT result FROM astra_project_runs").fetchone()[0], "[]")
