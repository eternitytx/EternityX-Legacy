"""Local historical cards only. No server or model needed."""
import unittest

from curator_discovery import discover


def row(uid, title, body, day, kind="experience", **values):
    event = dict(id="event-" + uid, note=uid, revision=1, occurred=86400 * day,
                 source="historical", owner="one", project="studio")
    return dict(id=uid, revision=1, event=event, title=title, body=body, record=None, metadata=False,
                topic="", explicit=False, project_keys=[], branch="", bucket=kind, kind=kind) | values


def run(*items, **overrides):
    return discover({c["id"]: c for c in items}, {c["id"]: overrides.get(c["id"], {}) for c in items})


class Discovery(unittest.TestCase):
    def test_global_evidence_types_and_title_only(self):
        a = row("a", "ab-ops 产品事实", "登记产品规格和销售口径", 1, "entity")
        b = row("b", "For ab-ops, when preparing 排期", "周三交付排期表", 6, "preference")
        c = row("c", "ab-ops / 评测资料", "归档续航评测资料", 10)
        m = row("m", "ab-ops 界面改版", "", 12, metadata=True)
        out = run(a, b, c, m)
        for uid in ("a", "b", "c"):
            item = out[uid]
            self.assertEqual((item["name"], item["state"], item["auto"]), ("ab-ops", "linked", True))
            self.assertTrue(set(item["supports"]) <= ({"a", "b", "c"} - {uid}))
            self.assertTrue(item["supports"])
        self.assertEqual(out["m"]["state"], "candidate")
        self.assertFalse(any(p["state"] == "linked" for p in run(a, m).values()))
        self.assertFalse(run(a, dict(b, branch="dev"), dict(c, locked=True)))
        self.assertFalse(run(a, b, b={"model": "declined"}))
        self.assertFalse(run(a, b, b={"model": "conflict"}))

    def test_alias_reserved_and_no_duplicate_votes(self):
        a = row("a", "综合质检工作台", "简称星帆。配置质检接口。", 1, "entity")
        b = row("b", "综合质检工作台/UI改版", "已调整详情界面布局", 7)
        c = row("c", "星帆排期", "列出每周交付时间", 11, "preference")
        out = run(a, b, c)
        self.assertEqual(out["c"]["name"], "综合质检工作台")
        self.assertIn("a", out["c"]["supports"])
        self.assertEqual(out["b"]["state"], "linked")
        self.assertNotIn("a", run(dict(a, record={"topic":"正式档案"}), b))
        self.assertNotIn("a", run(a, b, a={"project": dict(state="linked", name="手动")}))
        for other in (dict(b, body=a["body"]), dict(b, event=dict(b["event"], occurred=86400)),
                      dict(b, event=dict(b["event"], id=a["event"]["id"]))):
            self.assertFalse(any(p["state"] == "linked" for p in run(a, other).values()))
        self.assertFalse(run(a, dict(b, body="如果改版界面会更好。")))
        self.assertFalse(run(a, dict(b, event=dict(b["event"], owner="two"))))
        self.assertFalse(run(dict(a, title="耳机产品资料"), dict(b, title="耳机产品排期")))
