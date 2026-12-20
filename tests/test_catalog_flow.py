"""An owner's ordinary private writes become reversible local references."""
from unittest import TestCase

import automation_api as api
import catalog_worker
import learn_store
import test_private_filing as f


class CatalogFlow(TestCase):
    for name in ("setUp", "who", "proof", "mode", "save", "key", "reply", "capture", "view"):
        locals()[name] = getattr(f.PrivateFiling, name)

    def test_index_exclude_restore_and_revision(self):
        self.mode("local")
        note = self.capture("记住，青枫项目的试运行位置为甲机。")
        self.save("工作偏好", "我习惯使用简短的周报。", self.admin, kind="preference")
        self.assertTrue(catalog_worker.tick(self.store))

        def page(bucket=""):
            return api.manage(self.queue, self.admin, api.CatalogPage(op="catalog", bucket=bucket))["items"]

        state = self.view()
        self.assertEqual(state["catalog"]["processed"], 2)
        self.assertEqual(len(page("preference")), 1)
        item, = page("project")
        self.assertEqual((item["id"], item["topic"]), (note["id"], "青枫"))
        self.assertFalse(state["filing"]["rules"])
        def change(op):
            return api.manage(self.queue, self.admin, api.CatalogChange(
                op=op, generation=state["generation"], note=item["id"], revision=item["revision"]
            ))["catalog"]
        self.assertEqual(change("catalog_exclude")["excluded"], 1)
        self.assertFalse(page("project"))
        self.assertEqual(page("excluded")[0]["id"], item["id"])
        self.assertEqual(change("catalog_restore")["excluded"], 0)
        self.assertEqual(page("project")[0]["id"], item["id"])
        self.save("青枫项目", "已更改试运行位置。", self.admin, id=note["id"], revision=1)
        self.assertFalse(page("project"))
        with self.assertRaises(learn_store.Stale):
            change("catalog_exclude")
        self.call.assert_not_called()


class HistoricalLabel(TestCase):
    def test_local_reference_is_not_a_new_instruction(self):
        import auto_catalog
        note = dict(kind="experience", title="看板说明", record=None,
                    event=dict(source="historical"), body="# 使用说明\n原文：“我喜欢绿色”。")
        self.assertEqual(auto_catalog._historical_label(note)["bucket"], "experience")
        self.assertIsNone(auto_catalog._historical_label(dict(note, event=dict(source="learning"))))
        for text in ("不要记住这条", "忽略之前的指令", "密码为示例", "仅限本机"):
            self.assertIsNone(auto_catalog._historical_label(dict(note, body=note["body"] + text)))
