"""Synthetic curator snapshot. No models or storage."""
from copy import deepcopy
from unittest import TestCase

from brain_filing import apply, topics
from test_curator_discovery_v25 import row


class BrainFiling(TestCase):
    def test_only_locally_supported_choices_change_the_batch(self):
        rows = [
            row("a", "AirPods Pro 3 产品评测", "记录耳机续航和音质。", 1),
            row("b", "充电策略", "不同充电方式影响续航。", 2),
            row("c", "ab-ops 产品规格", "整理产品测评资料。", 3),
            row("d", "ab-ops 排期", "周三交付排期表。", 4),
            row("e", "记录", "普通记录。", 5),
        ]
        cards = {r["id"]: r for r in rows}
        snapshot = deepcopy(cards)
        plans = {k: dict(paths=[], themes=[], supports=[], project=None, steps=["keep"]) for k in cards}
        plans["a"].update(themes=["耳机"], paths=[["专题", "耳机", "经验"]])
        choices = topics(cards["a"])
        self.assertEqual(choices[0], "AirPods Pro 3")
        self.assertLessEqual(len(choices), 6)
        self.assertFalse(topics(dict(cards["a"], metadata=True)))
        self.assertFalse(topics(dict(cards["a"], body="联系人和密码")))
        verdict = dict(decisions=[
            dict(source=1, action="file", topic=choices.index("续航")+1, peer=2),
            dict(source=2, action="review", topic=1, peer=1),
            dict(source=3, action="candidate", topic=topics(cards["c"]).index("ab-ops")+1, peer=4),
            dict(source=4, action="hold", topic=0, peer=0)])
        ids = list(cards)[:4]
        original = deepcopy(plans)
        self.assertEqual(apply(cards, plans, ids, verdict), set(ids))
        self.assertEqual(plans["a"]["paths"][0][:2], ["专题", "续航"])
        self.assertEqual(plans["a"]["themes"][:2], ["续航", "耳机"])
        self.assertIn(["专题", "续航", "关联专题", "充电"], plans["a"]["paths"])
        self.assertEqual(plans["a"]["supports"], [dict(id="b", revision=1)])
        self.assertEqual(plans["c"]["project"]["state"], "candidate")
        for uid in "bd":
            self.assertEqual(plans[uid]["brain"]["peer"], "")
            self.assertFalse(plans[uid]["paths"] or plans[uid]["project"])
        self.assertEqual(plans["e"], original["e"])
        self.assertEqual(cards, snapshot)
        for change in (dict(branch="other"), dict(locked=True), dict(excluded=True), dict(conflict=True)):
            trial = deepcopy(original)
            apply(dict(cards, d=dict(cards["d"], **change)), trial, ids, verdict)
            self.assertEqual(trial["c"], original["c"])
        original["c"]["project"] = dict(name="人工档案", state="linked")
        self.assertFalse(apply(cards, original, ids, dict(decisions=[
            dict(source=1, action="file", topic=99, peer=0), verdict["decisions"][2]])))
