import json
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import handoff
from memory import Store
from recall import app_for
from test_store import Stub


class HandoffTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(temp.name, Stub())
        self.studio = self.store.auth(self.store.issue("a", "space", "Studio", "studio", True))
        self.writer = self.store.auth(self.store.issue("a", "space", "Codex", "write", True))
        self.api = TestClient(app_for(self.store, 19741))
        self.addCleanup(self.api.close)
        self.api.headers["Authorization"] = "Bearer " + self.store.issue(
            "a", "space", "Hermes", "read", True
        )
        self.query = dict(topic="青枫", branch="work")
        self.sample_number = 0

    def add(self, stage, title, actor=None, certainty="reported", **change):
        record = dict(self.query, stage=stage, certainty=certainty, evidence=title + "证据")
        record.update(change)
        # A repeated same-stage body is a review candidate, even with a new title.
        # Keep the long bodies distinct without copying the cue into the body.
        self.sample_number += 1
        body = "详情" * 500 + f"独立样本{self.sample_number}"
        item = self.store.save(
            actor or self.writer, dict(title=title, body=body, kind="event", record=record)
        )
        self.assertEqual(item["status"], "active", title)
        return item

    def get(self, **kw):
        r = self.api.post("/v1/handoff", json=dict(self.query, **kw))
        self.assertEqual(r.status_code, 200)
        return r.json()

    def test_no_implied_release(self):
        self.add("tested", "已测")
        self.add("accepted", "已验收", self.studio, "confirmed")
        self.add("released", "其他分支", branch="main")
        self.add("released", "其他主题", topic="乙")
        data = self.get()
        self.assertEqual(data["release"], "unknown")
        self.assertEqual(len(data["items"]), 2)
        self.assertNotIn("其他", data["text"])
        self.assertFalse(self.get(branch="")["items"])
        n = self.add("released", "上线声明")
        self.assertEqual(self.get()["release"], "reported")
        self.store.save(
            self.studio, dict(title="撤回", body="待核", id=n["id"], revision=1, status="archived")
        )
        self.assertEqual(self.get()["release"], "unknown")

    def test_limit_and_visibility(self):
        release = self.add("released", "上线", self.studio, "confirmed", evidence="证据" * 140)
        for i in range(3):
            self.add("tested", "测试" + str(i))
        self.assertEqual(len(self.get()["items"]), 2)
        data = self.get(limit=1, budget=512)
        self.assertEqual(data["release"], "confirmed")
        self.assertEqual(data["items"][0]["id"], release["id"])
        self.assertLessEqual(len(data["text"]), 512)
        self.assertEqual(data["omitted"], 1)
        for owner, space in [("a", "other"), ("b", "space")]:
            self.api.headers["Authorization"] = "Bearer " + self.store.issue(
                owner, space, "Reader", "read", True
            )
            self.assertEqual(self.get()["items"], [])
        self.api.headers["Authorization"] = "Bearer " + self.store.issue(
            "a", "space", "Reader", "read", False
        )
        self.assertEqual(self.api.post("/v1/handoff", json=self.query).status_code, 403)

    def test_focus_quality_and_legacy_selection(self):
        with patch("memory.stamp", side_effect=[f"2026-01-{i:02d}" for i in range(1, 29)]):
            proof = self.add("tested", "隔离回归", evidence="排班冲突 run-42")
            title = self.add("tested", "排班冲突", evidence="已复查")
            body = self.store.save(self.writer, dict(
                title="修复", body="例" * 260 + "排班冲突" + "文" * 500, kind="event",
                record=dict(self.query, stage="implemented", evidence="合成提交"),
            ))
            for i in range(18):
                self.add("tested", f"无关检查{i}", evidence="run-420")
        expected = [proof["id"], title["id"], body["id"]]
        result = self.get(focus="排班冲突")
        self.assertEqual([x["id"] for x in result["items"]], expected)
        self.assertEqual([x["reason"] for x in result["items"]], ["evidence", "title", "body"])
        self.assertIn("排班冲突", result["items"][2]["excerpt"])
        self.assertEqual(result, self.get(focus="排班冲突"))
        self.assertEqual(result["release"], "unknown")
        for cue, ids in [("ＲＵＮ-42", expected[:1]), ("排班 冲突", expected),
                         ("run-4", []), ("库存", []), ("run-420", None)]:
            with self.subTest(cue=cue):
                data = self.get(focus=cue, limit=3)
                if ids is None:
                    self.assertEqual(len(data["items"]), 3)
                    self.assertEqual(data["omitted"], 15)
                else:
                    self.assertEqual([x["id"] for x in data["items"]], ids)
                    self.assertEqual(data["omitted"], 0)
        legacy = self.get()
        self.assertEqual(legacy, self.get(focus="  "))
        self.assertEqual(legacy["items"][0]["title"], "无关检查17")
        self.assertEqual(len(legacy["items"]), 2)
        self.assertNotIn("reason", legacy["items"][0])

    def test_focus_budget_and_latest_release(self):
        with patch("memory.stamp", side_effect=["2026-01-01", "2026-01-02"]):
            old = self.add("released", "排班", self.studio, "confirmed")
            current = self.add("released", "新发布", evidence='"🔥' * 150)
        self.add("accepted", "排班验收", self.studio, "confirmed")
        for budget in (512, 650, 900, 1800, 6000):
            for limit in (1, 2, 12):
                data = self.get(focus="排班", budget=budget, limit=limit)
                self.assertLessEqual(len(data["text"]), budget)
                self.assertEqual(json.loads(data["text"].split("\n", 1)[1]),
                                 dict(release="reported", items=data["items"]))
                first = data["items"][0]
                self.assertEqual(first["id"], current["id"])
                self.assertEqual(first["reason"], "latest_release")
                self.assertEqual(first["revision"], 1)
                if "evidence" in first:
                    self.assertEqual(first["evidence"], '"🔥' * 150)
                self.assertLessEqual(len(data["items"]), limit)
                self.assertEqual(data["omitted"], 3 - len(data["items"]))
        self.assertIn(old["id"], data["text"])
        self.assertEqual(data["omitted"], 0)
        self.assertEqual(len(self.get(focus="无此项")["items"]), 1)

    def test_focus_short_budget_keeps_both_sources(self):
        released = self.add("released", "部署")
        tested = self.add("tested", "排班")
        data = self.get(focus="排班", budget=512)
        self.assertEqual([x["id"] for x in data["items"]], [released["id"], tested["id"]])
        self.assertEqual([x["evidence"] for x in data["items"]], ["部署证据", "排班证据"])
        self.assertLessEqual(len(data["text"]), 512)

    def test_pending_review_cannot_replace_release_or_change_hit_counts(self):
        published = self.add("released", "上线", self.studio, "confirmed")
        self.add("tested", "排班")
        before = [self.get(), self.get(focus="排班")]
        for stage in ("released", "tested"):
            pending = self.store.save(self.writer, dict(
                title="排班待复核", body=published["body"], kind="event", status="draft",
                record=dict(self.query, stage=stage, evidence="排班新报告"),
            ))
            self.assertEqual(pending["status"], "draft")
        self.assertEqual(before, [self.get(), self.get(focus="排班")])
        self.assertEqual(before[1]["release"], "confirmed")

    def test_focus_isolation_revision_and_revocation(self):
        baseline = self.get(focus="蓝图", limit=1)
        for owner, space in [("b", "space"), ("a", "elsewhere")]:
            other = self.store.auth(self.store.issue(owner, space, "Other", "write", True))
            self.add("released", "蓝图外部", other)
            self.add("tested", "蓝图检查", other)
        self.add("released", "蓝图主线", branch="Work")
        self.add("tested", "蓝图副本", topic="青枫二")
        self.assertEqual(self.get(focus="蓝图", limit=1), baseline)
        note = self.add("released", "蓝图当前")
        self.assertEqual(self.get(focus="蓝图")["release"], "reported")
        self.store.save(self.studio, dict(id=note["id"], revision=1, title="替换", body="新版本",
                        record=dict(self.query, stage="tested", evidence="蓝图")))
        changed = self.get(focus="蓝图")
        self.assertEqual(changed["release"], "unknown")
        self.assertEqual(changed["items"][0]["revision"], 2)
        self.assertNotIn("蓝图当前", changed["text"])
        self.store.save(self.studio, dict(id=note["id"], revision=2, title="归档", body="蓝图",
                        status="archived", record=dict(self.query, stage="released", evidence="蓝图")))
        self.assertEqual(self.get(focus="蓝图"), baseline)
        reader = self.store.auth(self.api.headers["Authorization"].split()[1])
        key = self.store.issue("a", "space", "Studio", "studio", True)
        response = self.api.delete("/v1/studio/clients/" + reader["id"],
                                   headers={"Authorization": "Bearer " + key})
        self.assertEqual(response.json(), {"revoked": True})
        self.assertEqual(self.api.post("/v1/handoff", json=dict(self.query, focus="蓝图")).status_code, 403)

    def test_focus_validation(self):
        for cue in ("token=fixture123", "recall-key://fixture", "/Users/fixture/a",
                    "a\nb", "fixture.recallkey", "ＦＯＯ password＝fixture", "甲" * 201, 3, None):
            with self.subTest(cue=cue):
                response = self.api.post("/v1/handoff", json=dict(self.query, focus=cue))
                self.assertIn(response.status_code, (400, 422))
                self.assertNotIn("fixture", response.text)
                self.assertNotIn("甲", response.text)
        self.assertNotIn("字" * 200, self.get(focus="字" * 200)["text"])
        for bad in (dict(limit=0), dict(limit=13), dict(budget=511), dict(budget=6001),
                    dict(owner="other"), dict(topic="")):
            response = self.api.post("/v1/handoff", json=dict(self.query, focus="查询", **bad))
            self.assertIn(response.status_code, (400, 422))

    def test_existing_database_index_and_query_scope(self):
        # Simulate a pre-index store, including tied times and a quoted selector.
        with self.store.db(True) as db:
            db.execute("DROP INDEX handoff_topic_branch")
        topic = "青枫' OR 1=1 --"
        with patch("memory.stamp", return_value="2026-01-01"):
            ids = [self.add("tested", f"核验{i}", topic=topic)["id"] for i in range(5)]
            self.add("released", "核验主线", topic=topic, branch="main")
            self.add("released", "核验其他")
        for _ in range(2):
            Store(self.store.root, None)
        selector = dict(self.query, topic=topic)
        with self.store.db() as db:
            db.execute("PRAGMA query_only=ON")
            for focused, sql in [(True, handoff._FOCUSED), (False, handoff._STAGES)]:
                plan = db.execute("EXPLAIN QUERY PLAN " + sql, (topic, "work", "space", "a"))
                self.assertTrue(any("SEARCH" in r[3] and "handoff_topic_branch" in r[3] for r in plan))
                rows = list(handoff.rows(db, self.writer, selector, focused))
                self.assertEqual([r["id"] for r in rows], sorted(ids, reverse=True)[:5 if focused else 1])
        self.assertEqual(self.get(topic=topic)["items"][0]["id"], max(ids))
        data = self.get(topic=topic, focus="核验", limit=2)
        self.assertEqual(data["release"], "unknown")
        self.assertEqual(data["omitted"], 3)
        self.assertEqual([r["id"] for r in data["items"]], sorted(ids, reverse=True)[:2])

    def test_moving_and_removing_metadata_is_immediate(self):
        old = self.add("released", "排班旧版", self.studio, "confirmed")
        new = dict(id=old["id"], title="迁入", body="排班新版本")
        self.store.save(self.studio, dict(new, revision=1, record=dict(
            topic="迁移", branch="", stage="tested", evidence="排班新证据")))
        for cue in ("", "排班"):
            data = self.get(focus=cue)
            self.assertEqual((data["release"], data["items"], data["omitted"]), ("unknown", [], 0))
            moved = self.get(topic="迁移", branch="", focus=cue)
            self.assertEqual(moved["items"][0]["revision"], 2)
            self.assertEqual(moved["release"], "unknown")
        self.store.save(self.studio, dict(new, revision=2))
        for cue in ("", "排班"):
            data = self.get(topic="迁移", branch="", focus=cue)
            self.assertEqual((data["items"], data["omitted"]), ([], 0))

    def test_private_denial_is_independent_of_existence(self):
        self.add("tested", "排班")
        self.assertEqual(self.get(focus="不存在"), self.get(topic="空白", focus="排班"))
        self.api.headers["Authorization"] = "Bearer " + self.store.issue(
            "a", "space", "Reader", "read", False
        )
        denied = []
        for topic in ("青枫", "空白"):
            for cue in ("", "排班"):
                response = self.api.post("/v1/handoff", json=dict(topic=topic, branch="work", focus=cue))
                self.assertEqual(response.status_code, 403)
                self.assertEqual(set(response.json()), {"detail"})
                denied.append(response.text)
        self.assertEqual(len(set(denied)), 1)
