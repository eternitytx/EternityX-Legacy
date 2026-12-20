"""Full local collection, planning, grouped Studio reads, withdrawal and portable backup."""
from unittest import TestCase

import automation_api as api
import catalog_worker
import curator
import snapshots
import test_private_filing as fixture


class CuratorFlow(TestCase):
    for name in ("setUp", "who", "proof", "mode", "save", "key", "reply", "capture", "view"):
        locals()[name] = getattr(fixture.PrivateFiling, name)

    def process(self):
        for _ in range(32):
            if not catalog_worker.tick(self.store) and not curator.tick(self.queue):
                return
        self.fail("Planner did not settle")

    def page(self, **values):
        return api.manage(self.queue, self.admin, api.CuratorPage(op="curator", **values))

    def test_topic_project_and_revocation(self):
        self.mode("local")
        n = self.capture("记住，青枫项目的试运行位置为甲机。")
        self.save("周报偏好", "我习惯在周报中保留报表和销量。", self.admin, kind="preference")
        self.save("复盘", "汇总销量需要注明月份。", self.admin, kind="experience")
        self.process()
        state = self.view()
        self.assertEqual(state["curator"]["processed"], 3)
        data = self.page()
        self.assertEqual(len(data["items"]), 3, data)
        current = next(i for i in data["items"] if i["id"] == n["id"])
        self.assertEqual(current["project"]["state"], "linked")
        self.assertEqual(len(self.page(state="theme", group="销量")["items"]), 2)
        self.assertFalse(curator.tick(self.queue))
        api.manage(self.queue, self.admin, api.CatalogChange(
            op="catalog_exclude", note=n["id"], revision=1, generation=state["generation"]))
        self.assertNotIn(n["id"], str(self.page()))
        self.process()
        self.assertEqual(len(self.page()["items"]), 2)
        self.call.assert_not_called()
        snapshots.backup(self.store, self.store.root / "portable")

    def test_unseeded_work_is_filed_and_loses_support(self):
        from unittest.mock import patch
        import time

        self.mode("local")
        with patch("memory_events._time", return_value=int(time.time()) - 1):
            a = self.save("ab-ops 产品事实", "登记产品规格和销售口径。", self.admin, kind="entity")
        self.save("ab-ops 排期", "周三交付排期表。", self.admin, kind="preference")
        self.process()
        data = self.page()
        self.assertEqual([(p["name"], p["count"]) for p in data["profiles"]], [("ab-ops", 2)], data)
        self.assertEqual(len(self.page(path=["项目", "ab-ops"])["items"]), 2)
        api.manage(self.queue, self.admin, api.CatalogChange(
            op="catalog_exclude", note=a["id"], revision=1, generation=self.view()["generation"]))
        self.assertFalse(self.page()["profiles"])
        self.process()
        self.assertFalse(self.page()["profiles"])
        self.call.assert_not_called()
