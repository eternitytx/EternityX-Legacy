"""Synthetic cross-run evidence, including precomputed toy embeddings."""
import unittest

import numpy as np

import curator_search
from horizon_graph import components, neighbors


def card(uid, title, body, topic="", branch="main", **event):
    meta = dict(id="ev-" + uid, project="lab", owner="a", note=uid, revision=1,
                scope="private", status="active", source="historical", batch="migration", occurred=100)
    meta.update(event)
    return dict(id=uid, title=title, body=body, event=meta, kind="fact", metadata=False,
                record=None, revision=1, explicit=bool(topic), topic=topic, project_keys=[], branch=branch)


class HorizonGraph(unittest.TestCase):
    def test_paraphrase_beyond_same_run_and_duplicates(self):
        cards = {"a": card("a", "静音", "夜间关闭提示音。"),
                 "b": card("b", "勿扰", "入睡后保持安静。"),
                 "copy": card("copy", "偏好", "夜间 关闭提示音"),
                 "same": card("same", "夜晚", "另一份转述", source_event="ev-a"),
                 "noise": card("noise", "采光", "窗台花盆")}
        for i in range(40):
            uid = f"local{i}"
            cards[uid] = card(uid, "静音", f"同批草图{i}")
        runs = {u: "a" if u.startswith("local") else u for u in cards}
        index = curator_search.build(None, None, ("lab", "a"), cards)
        for u in cards:
            if u != "noise":
                index.vectors[u] = np.array([[1., 0.], [1., 0.]], dtype=np.float32)
        self.assertEqual(neighbors(index, cards, runs, "a", "theme"), ["b"])
        self.assertEqual(components(index, cards, {u: u for u in ("a", "b", "copy", "same", "noise")}),
                         [["a", "b"]])

    def test_scope_alias_and_limits(self):
        cards = {"a": card("a", "河湾观测", "内部代号 BlueTide。"),
                 "b": card("b", "BlueTide 取样", "午后收集样本。")}
        for uid, opts in (("owner", dict(owner="z")), ("space", dict(project="z")),
                          ("branch", dict(branch="Main")), ("topic", dict(topic="南岸")),
                          ("model", dict(source="model")), ("meta", {}), ("formal", {})):
            cards[uid] = card(uid, "河湾观测", uid, **opts)
        cards["meta"]["metadata"] = True
        cards["formal"]["record"] = dict(topic="河湾", branch="main")
        for i in range(16):
            uid = f"task{i}"
            cards[uid] = card(uid, f"工单{i}", f"事项{i}", topic="云帆")
        runs = {u: u for u in cards}
        idx = curator_search.build(None, None, ("lab", "a"), cards)
        self.assertEqual(neighbors(idx, cards, runs, "a", "project"), ["b"])
        self.assertEqual(neighbors(idx, cards, runs, "missing", "theme"), [])
        self.assertEqual(neighbors(idx, cards, runs, "a", "unknown"), [])
        peers = neighbors(idx, cards, runs, "task0", "evolution")
        self.assertEqual(len(set(peers)), 12)
        self.assertTrue(all(u.startswith("task") and u != "task0" for u in peers))
        for u in ("a", "b"):
            cards[u]["event"].update(source="learning", batch="same-turn")
        self.assertEqual(neighbors(idx, cards, runs, "a", "conflict"), [])
