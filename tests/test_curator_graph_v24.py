"""Pure synthetic cards, without a store, model or filesystem fixture."""
import unittest

from curator_graph import chronology, facets, project


def card(i, title, body="", owner="a", **fields):
    return dict(id=str(i), revision=1, event=dict(project="space", owner=owner, occurred=i),
                kind="fact", title=title, body=body, topic="", explicit=False, record=None,
                project_keys=[], branch="", metadata=False, bucket="fact") | fields


class Graph(unittest.TestCase):
    def test_facets_title_clues_and_metadata(self):
        row = card(1, "BlueKite 数据库备份", "服务器故障，下一步排障。")
        tags = facets(row)
        self.assertIn("数据库", tags)
        self.assertIn("待办与问题", tags)
        self.assertLessEqual(len(tags), 4)
        peers = [card(2, "BlueKite 构建"), card(3, "BlueKite 发布", owner="b"),
                 card(4, "BlueKite 部署", branch="dev")]
        match = project(row, peers)
        self.assertEqual((match["name"], match["state"], match["supports"]), ("BlueKite", "candidate", ["2"]))
        meta = card(5, "青枫项目的进度", "数据库归档", metadata=True, topic="其他", explicit=True)
        self.assertNotIn("数据库", facets(meta))
        self.assertEqual(project(meta, [])["state"], "candidate")
        self.assertIsNone(project(card(6, "客服看板"), [card(7, "客服看板更新")]))

    def test_evidence_ambiguity_and_locks(self):
        anchor = card(2, "工程说明", "内部代号松果。", record=dict(topic="青枫", branch=""))
        peer = card(1, "松果回归")
        self.assertEqual(project(anchor, [peer])["state"], "linked")
        self.assertEqual(project(peer, [anchor])["name"], "青枫")
        self.assertEqual(project(peer, [anchor])["state"], "candidate")
        other = card(3, "另一工程", "简称松果。", topic="星云", explicit=True)
        self.assertIsNone(project(peer, [anchor, other]))
        self.assertIsNone(project(dict(peer, locked=True), [anchor]))
        self.assertIsNone(project(dict(peer, project_keys=["青枫", "星云"]), [anchor]))
        self.assertIsNone(project(dict(peer, body="松果项目负责人"), [anchor]))
        named = card(7, "青枫项目的部署")
        match = project(named, [anchor, card(4, "青枫项目的设计", explicit=True, topic="青枫")])
        self.assertEqual((match["state"], match["supports"]), ("linked", ["4", "2"]))

    def test_time_and_diversity(self):
        cards = [card(i, "记录") for i in range(1, 9)]
        cards[1]["kind"] = "decision"
        self.assertEqual(chronology(cards[::-1]), ["2", "5", "6", "7", "8"])
        self.assertFalse(chronology(cards + [card(9, "记录", owner="b")]))
