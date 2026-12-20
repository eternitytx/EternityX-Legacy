import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import library
from library_topics import classify
from memory import Store, new_id
from recall import app_for
from test_store import Stub


class TopicTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(root, Stub())
        self.admin = self.store.auth(self.store.issue("A", "P", "Studio", "studio", True))
        self.reader = self.store.auth(self.store.issue("A", "P", "Bot", "read", True))

    def add(self, title, category="历史事件", lane="library", owner="A", project="P",
            scope="private", date="2026-07-10", body="可见摘要"):
        uid = new_id()
        with self.store.db(True) as db:
            db.execute(
                "INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (uid, uid, uid, "viking://hidden", "[]", date, "", project, owner, scope,
                 category, lane, title, body, "", "", "[]", ""),
            )
            library.index(db, dict(id=uid, lane=lane, title=title, body=body))
        return uid

    def search(self, **kwargs):
        return library.search(self.store, self.admin, admin=True, **kwargs)

    def test_workflow_specificity(self):
        for title, label in [
            ("首轮与终审误交付", "交付异常"), ("首轮双线审核", "首轮审核"),
            ("单通修复首轮审核", "修复与重审"), ("独立防漏终审", "防漏复核"),
            ("复检终审", "复检与复查"), ("首轮与终审", "多轮联合审核"),
            ("常规终审", "终审"), ("无明确阶段", "综合任务"),
        ]:
            self.assertEqual(classify("历史质检任务", title), ("质检与复盘", label))
        self.assertEqual(classify("历史事件", "Ｈｅｒｍｅｓ 记录"), ("助手与模型", "Hermes"))

    def test_visibility_and_private_metadata(self):
        self.add("面试", owner="B")
        self.add("设备", project="Q")
        self.add("培训", owner="B", scope="shared", lane="review")
        self.add("日语", lane="memory")
        self.add("手表", lane="duplicate")
        uid = self.add("摄影", owner="B", scope="shared", date="invalid")
        data = self.search(month="undated")
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["facets"]["tree"], {"设计与内容": {"摄影与图像": 1}})
        self.assertEqual(data["facets"]["months"], {"undated": 1})
        self.assertNotIn("uri", data["items"][0])
        self.assertEqual(library.read(self.store, self.admin, uid, True)["subtopic"], "摄影与图像")
        self.assertNotIn("topic", library.read(self.store, self.reader, uid))
        self.assertNotIn("facets", library.search(self.store, self.reader, "摄影"))
        with self.assertRaises(PermissionError):
            library.search(self.store, self.reader, "摄影", topic="设计与内容")
        with self.assertRaises(PermissionError):
            library.search(self.store, self.reader, "摄影", admin=True)

    def test_cross_filter_before_pagination(self):
        for i in range(13):
            self.add("专项首轮审核", "历史质检任务", date=f"2026-07-{i+1:02}")
        self.add("专项终审", "历史质检任务", lane="prior")
        self.add("专项终审", "历史质检任务", date="2026-08-01")
        self.add("专项首轮审核", "历史质检任务", lane="review")
        self.add("首轮审核", "历史质检任务", body="recall-key://" + "1"*32)
        args = dict(query="专项", category="历史质检任务", month="2026-07",
                    topic="质检与复盘", subtopic="首轮审核", lane="library", limit=8)
        data = self.search(**args)
        self.assertEqual(data["total"], 13)
        self.assertEqual(data["facets"]["lanes"], {"library": 13, "review": 1})
        self.assertEqual(data["facets"]["tree"], {"质检与复盘": {"首轮审核": 13}})
        self.assertEqual(data["facets"]["months"], {"2026-07": 13})
        self.assertEqual(len(data["facets"]["days"]), 13)
        page = self.search(**args, page=1)
        self.assertEqual(len(page["items"]), 5)
        self.assertEqual(page["items"][0]["source_date"], "2026-07-05")
        self.assertEqual(page["facets"], data["facets"])
        self.assertEqual(self.search(**args, day="2026-07-07")["total"], 1)
        self.assertEqual(self.search(**args, page=8)["items"], [])
        self.assertEqual(self.search(sealed=True)["total"], 1)
        self.assertEqual(self.search(**args, sealed=True)["facets"]["tree"], {})
        with self.assertRaises(ValueError):
            self.search(**args, day="2026-08-01")

    def test_api_and_client_boundaries(self):
        self.add("日语学习")
        with TestClient(app_for(self.store, 19741)) as api:
            def headers(access):
                return {"Authorization": "Bearer " + self.store.issue("A", "P", "Test", access, True)}
            path = "/v1/studio/library"
            h = headers("studio")
            resp = api.post(path, json={"topic": "培训与学习"}, headers=h)
            self.assertEqual(resp.json()["items"][0]["subtopic"], "语言学习")
            self.assertEqual(api.post(path, json={"lane": "memory"}, headers=h).status_code, 422)
            self.assertEqual(api.post(path, json={"day": "2026-07-12"}, headers=h).status_code, 400)
            self.assertEqual(api.post(path, json={}, headers=headers("read")).status_code, 403)
            self.assertEqual(api.post("/v1/library/search", json={"query": "日语", "topic": "测试"},
                                      headers=headers("read")).status_code, 422)
