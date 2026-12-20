import tempfile
import unittest

import dossier
from memory import Store
from test_store import Stub


class DecisionReview(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Store(root.name, Stub())
        self.a = self.store.auth(self.store.issue("a", "work", "Hermes", "write", True))
        self.b = self.store.auth(self.store.issue("a", "work", "Codex", "write", True))
        self.meta = dict(topic="青枫", branch="main", stage="decided", evidence="会议结论")
        self.old = dict(
            title="部署决定", body="服务目前运行在甲主机", kind="decision", record=self.meta
        )
        self.new = dict(
            title="当前部署位置", body="服务已改到乙主机", kind="decision", record=self.meta
        )
        self.store.save(self.a, self.old)

    def test_review_across_titles(self):
        for phrase in [
            self.new["body"],
            "服务已部署在乙主机",
            "服务部署位置改为乙主机",
            "服务现在运行在乙主机",
        ]:
            data = dict(self.new, body=phrase)
            self.assertEqual(self.store.classify(self.b, data)["rule"], "conflict")
            self.assertEqual(self.store.save(self.b, data)["status"], "draft")
        self.assertEqual(
            [x["body"] for x in dossier.current(self.store, self.b)["items"]], [self.old["body"]]
        )

    def test_avoid_false_scope_and_subject_matches(self):
        for change in [
            dict(record=dict(self.meta, topic="其他")),
            dict(record=dict(self.meta, branch="dev")),
            dict(body="服务运行在甲主机。"),
            dict(body="缓存服务运行在乙主机"),
            dict(body="计划将服务部署在乙主机"),
            dict(record=dict(self.meta, stage="proposed")),
        ]:
            self.assertEqual(
                self.store.classify(self.b, dict(self.new, **change))["status"], "active"
            )
        other = self.store.auth(self.store.issue("b", "work", "Hermes", "write", True))
        self.assertEqual(
            self.store.save(other, dict(self.new, body="服务运行在乙主机"))["status"], "active"
        )

    def test_no_cross_branch_autosupersession(self):
        note = dict(self.new, title="端口", body="接口端口为8080")
        self.store.save(self.b, note)
        changed = dict(note, title="更改", body="接口端口改为8090", event_id="edit-1")
        first = self.store.save(self.a, changed)
        self.assertEqual(first["status"], "draft")
        self.assertEqual(first["id"], self.store.save(self.a, changed)["id"])
