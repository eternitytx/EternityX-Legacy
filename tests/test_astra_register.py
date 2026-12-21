"""Global project discovery after a real daily read, with synthetic notes and a mocked Astra."""
import json
import unittest
from unittest.mock import patch

import agent_models
import agent_policy
import agent_tools
import astra_decisions
import astra_register as register
import managed_learning
import project_discovery
import project_reasoning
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
        self.goal = self.save("库存展示", "极光的库存变化需要按分类展示。", self.admin)
        self.progress = self.save("筛选交付", "库存看板已完成分类筛选。", self.admin)

    def day(self, day):
        while project_discovery.tick(self.store):
            pass
        self.call.side_effect = lambda *a: test_daily_full.DailyReading.reply(self, *a)
        test_daily_full.DailyReading.tick(self, test_astra_daily.at(5, day))
        while managed_learning.batch(self.queue, True):
            pass
        daily = [json.loads(c.args[2]["text"]) for c in self.call.call_args_list]
        self.call.reset_mock()
        self.call.side_effect = self.decide
        self.queue._projects_poll = 0
        return daily

    def decide(self, provider, model, message):
        data = json.loads(message["text"])
        if data["phase"] == "read" and len(data["rows"]) == 1:
            return agent_models.Reply(dict(projects=[]), USAGE, model.model)
        refs = [dict(ref=row["ref"], role="需求" if row["title"] == self.goal["title"] else "进展")
                for row in data["rows"]]
        prior = next((p["key"] for p in data.get("prior", []) if p["name"] == "极光看板"), "")
        project = dict(name="极光看板", prior=prior, refs=refs)
        return agent_models.Reply(dict(projects=[project]), USAGE, model.model)

    def drain(self):
        for _ in range(10):
            if not register.tick(self.queue):
                break
        else:
            self.fail("project registration did not finish")
        self.assertTrue(self.call.called)
        requests = []
        for call in self.call.call_args_list:
            provider, model, message = call.args
            self.assertEqual((provider, model.model), ("astra", agent_tools.ASTRA))
            data = json.loads(message["text"])
            self.assertIn(data["phase"], ("read", "merge"))
            requests.append(data)
        self.assertEqual(requests[0]["phase"], "read")
        return requests

    def read(self):
        with self.store.db() as db:
            return project_discovery.overview(db, self.admin, self.store.encoder, self.queue.providers,
                                              queue=self.queue)

    def test_daily_without_local_candidates(self):
        self.start()
        expected = {self.goal["id"], self.progress["id"]}
        changed = set()
        for day in (17, 18):
            if day == 18:
                delivery = self.save("报表导出", "库存变化报表导出已完成。", self.admin)
                changed.add(delivery["id"])
                expected.update(changed)
            self.day(day)
            self.assertEqual(self.read()["groups"], [])
            requests = self.drain()
            self.assertEqual(requests[-1]["phase"], "merge")
            if day == 17:
                self.assertNotIn("极光看板", str(requests[0]))
            else:
                prior, = requests[-1]["prior"]
                self.assertEqual(prior["name"], "极光看板")
                self.assertEqual(len(prior["refs"]), 2)
            data = self.read()
            self.assertEqual(data["groups"], [])
            project, = data["auto_projects"]
            self.assertEqual((project["name"], project["branch"]), ("极光看板", ""))
            self.assertEqual({r["id"] for r in project["refs"]}, expected)
            self.assertEqual({r["id"] for r in project["refs"] if r["changed"]}, changed)
            status = data["auto_status"]
            self.assertEqual((status["origin"], status["state"], status["day"]),
                             ("global", "done", f"2026-12-{day}"))
            self.assertEqual(status["analyzed"], len(expected))
        with self.store.db(True) as db:
            db.execute("UPDATE discovery_index SET decision='reject' WHERE owner=?", (self.who[1],))
        self.assertFalse(self.read()["auto_projects"])

    def test_merge_finds_project_across_pages_without_proposals(self):
        self.start()
        self.day(17)
        pages = project_reasoning.pages

        def one_per_page(notes):
            for note in notes:
                yield from pages([note])

        with patch.object(project_reasoning, "pages", one_per_page):
            requests = self.drain()
        self.assertEqual([(r["phase"], len(r["rows"])) for r in requests],
                         [("read", 1), ("read", 1), ("merge", 2)])
        self.assertFalse(requests[-1]["proposals"])
        project, = self.read()["auto_projects"]
        self.assertEqual(project["name"], "极光看板")
        self.assertEqual({r["id"]: r["role"] for r in project["refs"]},
                         {self.goal["id"]: "需求", self.progress["id"]: "进展"})

    def test_unauthorized_sources_never_reach_astra(self):
        self.start()
        self.save("其他账号", "橙色门店的库存报表已更新。", self.other)
        self.save("未绑定设备", "绿色门店的库存报表已更新。", self.key("a", "Desk B"))
        local = self.save("本地备注", "蓝色门店的库存报表已更新。", self.admin)
        with self.store.db(True) as db:
            agent_policy.protect(db, self.who, agent_policy.Private(
                op="private", note=local["id"], revision=local["revision"], enabled=True))
        requests = self.day(17) + self.drain()
        for marker in ("橙色门店", "绿色门店", "蓝色门店", "其他账号", "未绑定设备", "本地备注"):
            self.assertNotIn(marker, str(requests))
        data = self.read()
        status = data["auto_status"]
        self.assertEqual((status["scanned"], status["eligible"], status["analyzed"], status["excluded"]),
                         (4, 2, 2, 2))
        project, = data["auto_projects"]
        self.assertEqual({r["id"] for r in project["refs"]}, {self.goal["id"], self.progress["id"]})

    def test_model_failure_preserves_previous_day(self):
        self.start()
        self.day(17)
        self.drain()
        previous, = self.read()["auto_projects"]
        self.save("报表导出", "库存变化报表导出已完成。", self.admin)
        self.day(18)

        def fail_merge(provider, model, message):
            if json.loads(message["text"])["phase"] == "merge":
                raise agent_models.CallError("model")
            return self.decide(provider, model, message)

        self.call.side_effect = fail_merge
        self.assertEqual(self.drain()[-1]["phase"], "merge")
        data = self.read()
        self.assertEqual(data["auto_status"]["state"], "error")
        self.assertEqual(data["auto_projects"], [previous])

    def test_revocation(self):
        self.start()
        self.day(17)

        def revoke(*args):
            with self.store.db(True) as db:
                astra_decisions.configure(db, self.who, self.queue, False)
            return self.decide(*args)

        self.call.side_effect = revoke
        self.drain()
        self.call.assert_called_once()
        self.assertNotIn("auto_status", self.read())
        with self.store.db() as db:
            self.assertEqual(db.execute(
                "SELECT count(*) FROM astra_project_scans WHERE archives<>'[]'").fetchone()[0], 0)
