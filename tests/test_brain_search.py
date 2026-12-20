"""A synthetic, lexical-only batch, with no model or persistent storage."""
import unittest

import brain_search
import curator_search


class BrainSearch(unittest.TestCase):
    def test_anchor_focus_and_private_boundaries(self):
        cards = {}

        def add(uid, title, body="已完成测试。", owner="a", topic="", branch="main", metadata=False):
            event = dict(project="lab", owner=owner, note=uid, revision=1, occurred=100,
                         scope="private", status="active")
            cards[uid] = dict(id=uid, title=title, body=body, event=event, kind="fact",
                              record=None, revision=1, explicit=False, topic=topic,
                              project_keys=[], branch=branch, metadata=metadata)

        add("a", "河湾观测", "内部代号 BlueTide。")
        add("b", "BlueTide 取样")
        add("c", "例行会议")
        add("foreign", "河湾观测", owner="b")
        add("branch", "河湾观测", branch="Main")
        add("project", "河湾观测", topic="别处")
        add("meta", "河湾观测", metadata=True)
        for i in range(15):
            add(f"obs{i}", f"河湾观测采集{i}")
        index = curator_search.build(None, None, ("lab", "a"), cards)
        pool = ["a", "foreign", "branch", "project", "meta", "b", "c", "b"]
        self.assertEqual(brain_search.seed(index, cards, pool), ["a", "b"])
        self.assertEqual(brain_search.seed(index, cards, ["c", "b"]), ["c"])
        self.assertEqual(len(brain_search.seed(index, cards, list(cards))), 3)
        batch = ["c", "a"]
        more = brain_search.expand(index, cards, batch, 2, "project")
        self.assertEqual(len(set(more)), 8)
        self.assertEqual(more[0], "b")
        self.assertTrue(all(uid.startswith("obs") for uid in more[1:]))
        for focus in (0, True, 1, 3):
            self.assertFalse(brain_search.expand(index, cards, batch, focus, "theme"))
        self.assertFalse(brain_search.expand(index, cards, ["a", "branch"], 1, "conflict"))
        self.assertFalse(brain_search.expand(index, cards, batch, 2, "other"))
