"""Isolated lifecycle probes. No configured hosts, credentials, or online providers."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import time
from unittest import TestCase
from unittest.mock import patch

import learn_store
import learn_worker
import test_learning_store as fixture

ACTIVE, UPDATE, RETIRE = fixture.ACTIVE, fixture.UPDATE, fixture.RETIRE
SLOT = "海蓝服务的部署位置"
OTHER = "我确认海蓝服务部署在丁机。"


class LearningCycle(TestCase):
    def setUp(self):
        self.t = t = fixture.LearningTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        # Legitimate delayed arrivals, with opt-in preceding every generated event.
        self.now = int(time.time())
        with patch("time.time", return_value=self.now - 240):
            t.enable()
            self.api = t.key("Api")
            t.bind(self.api)

    def context(self, limit=4):
        items = self.t.store.context(self.t.hermes, "海蓝服务部署位置", limit)["items"]
        return [x["content"] for x in items]

    def test_same_value_detail_survives_conflicting_supplement_and_correction(self):
        t = self.t
        t.turn(ACTIVE)
        for text in ("补充：海蓝服务的部署位置：乙机。", "补充：海蓝服务部署在甲机，海蓝服务部署在丙机。",
                     "补充：海蓝服务部署在甲机，实际部署在丁机。"):
            self.assertEqual(t.turn(text)["status"], "pending")
        self.assertEqual(self.context(), ["海蓝服务部署在甲机"])
        self.assertEqual(t.turn(UPDATE)["status"], "updated")
        self.assertEqual(t.turn(fixture.MORE)["status"], "merged")
        result = t.turn("更正：海蓝服务的部署位置从乙机改为丁机。")
        self.assertEqual((result["status"], result["conflict"]), ("pending", True))
        self.assertIn("负责报表", self.context()[0])
        self.assertNotIn("丁机", self.context()[0])

    def test_old_value_must_be_the_whole_value_not_a_prefix_or_an_aside(self):
        t = self.t
        original = t.turn("我确认海蓝服务部署在甲机2。")
        for change in (UPDATE, "忘记海蓝服务部署在甲机。"):
            self.assertEqual(t.turn(change)["status"], "pending")
        self.assertEqual(self.context(), [original["body"]])
        other = t.turn("我确认山丘服务部署在乙机，甲机作为备用。")
        self.assertEqual(t.turn("更正：山丘服务的部署位置从甲机改为丙机。")["status"], "pending")
        self.assertEqual(t.store.read(t.hermes, other["note"])["body"], other["body"])

    def test_undo_and_retire_block_reworded_replay(self):
        t = self.t
        a = t.turn(ACTIVE)
        t.change("undo", ids=[a["id"]])
        alias = "我确认海蓝服务的部署位置为甲机。"
        self.assertEqual(t.turn(alias, t.hermes)["status"], "ignored")
        self.assertEqual(self.context(), [])
        t.change("restore", ids=[a["id"]])
        self.assertEqual(t.turn(RETIRE)["status"], "retired")
        self.assertEqual(t.turn(alias, t.hermes)["status"], "ignored")
        self.assertEqual(self.context(), [])

    def test_mixed_values_and_significant_version_digits(self):
        t = self.t
        mixed = t.turn("记住：海蓝服务部署在甲机，海蓝服务部署在乙机。")
        self.assertEqual((mixed["status"], mixed["can_approve"]), ("pending", False))
        self.assertEqual(self.context(), [])
        self.assertEqual(t.turn("我确认黄石项目的版本号是1.2。")["status"], "added")
        self.assertEqual(t.turn("我确认黄石项目的版本号是12。")["status"], "pending")
        self.assertEqual(t.turn("更正：黄石项目的版本号从1.2改为2.4。")["status"], "updated")

    def test_approval_rechecks_other_records_created_after_the_proposal(self):
        t = self.t
        original = t.turn(ACTIVE)
        proposed = t.turn(UPDATE, self.api)
        self.assertTrue(proposed["can_approve"])
        t.store.save(t.admin, dict(title=SLOT, kind="entity", body="海蓝服务部署在丁机"))
        self.assertFalse(t.overview()["items"][0]["can_approve"])
        with self.assertRaises(learn_store.Stale):
            t.change("approve", ids=[proposed["id"]])
        self.assertEqual(t.store.read(t.hermes, original["note"])["body"], original["body"])

    def test_review_clock_blocks_offline_edit_and_retire_after_undo(self):
        t = self.t
        t.turn(ACTIVE, occurred_at=self.now-180)
        b = t.turn(UPDATE, occurred_at=self.now-160)
        t.change("undo", ids=[b["id"]])
        for text in (UPDATE, RETIRE):
            stale = t.turn(text, t.hermes, occurred_at=self.now-100)
            self.assertEqual((stale["status"], stale["conflict"]), ("pending", True))
            t.change("reject", ids=[stale["id"]])
        self.assertEqual(self.context(), ["海蓝服务部署在甲机"])
        gone = t.turn(RETIRE)
        t.change("undo", ids=[gone["id"]])
        self.assertEqual(t.turn(RETIRE, t.hermes, occurred_at=self.now-20)["status"], "pending")
        self.assertEqual(self.context(), ["海蓝服务部署在甲机"])

    def test_review_clock_blocks_queued_edit_after_human_confirmation(self):
        t = self.t
        with patch("time.time", return_value=self.now-200):
            t.setup_mode(policy="review")
        a = t.turn(ACTIVE, occurred_at=self.now-180)
        with patch("time.time", return_value=self.now-120):
            t.setup_mode()
        t.turn(UPDATE, t.hermes, run=False, occurred_at=self.now-100)
        t.change("approve", ids=[a["id"]])
        learn_worker.batch(t.queue, False)
        self.assertEqual(t.overview()["items"][0]["status"], "pending")
        self.assertEqual(self.context(), [a["body"]])

    def test_restore_and_undo_recheck_occupied_slot(self):
        t = self.t
        first = t.turn(ACTIVE)
        retired = t.turn(RETIRE)
        replacement = t.turn(OTHER)
        self.assertEqual(replacement["status"], "added")
        rows = t.overview()["items"]
        self.assertFalse(rows[1]["can_undo"])
        self.assertFalse(rows[2]["can_restore_version"])
        with self.assertRaises(learn_store.Stale):
            t.change("undo", ids=[retired["id"]])
        with self.assertRaises(learn_store.Stale):
            t.change("restore_version", ids=[first["id"]], current_revision=2)
        self.assertEqual(self.context(), [replacement["body"]])

    def test_conflict_gate_includes_existing_entities_and_mixed_lines(self):
        t = self.t
        t.turn(ACTIVE)
        row = t.store.save(t.admin, dict(title=SLOT, kind="entity", body="海蓝服务的部署位置：乙机"))
        self.assertEqual(self.context(1), [])
        self.assertEqual(self.context(), [])
        self.assertEqual(len(t.store.search(t.codex, "海蓝服务")), 2)
        t.store.save(t.admin, dict(id=row["id"], revision=1, title=SLOT, kind="entity",
                                   body="海蓝服务部署在甲机\n海蓝服务的部署位置：丙机"))
        self.assertEqual(self.context(1), [])

    def test_api_cannot_lend_votes_or_block_a_trusted_explicit_save(self):
        t = self.t
        for index, client in enumerate((self.api, self.api, t.codex, t.hermes, t.codex)):
            item = t.turn("请用表格输出。", client, occurred_at=self.now-30+index)
            self.assertEqual(item["status"], "added" if index == 4 else "ignored")
        api = t.turn(fixture.PIN, self.api)
        self.assertEqual(api["status"], "pending")
        self.assertEqual(t.turn(fixture.PIN, t.hermes)["status"], "added")
        with self.assertRaises(learn_store.Stale):
            t.change("approve", ids=[api["id"]])
        self.assertEqual(len(t.store.search(t.codex, "默认语言")), 1)

    def test_concurrent_approval_or_rejection_has_only_one_winner(self):
        t = self.t
        item = t.turn(fixture.PIN, self.api)
        version = t.overview()["version"]
        start = Barrier(2)

        def review(op):
            start.wait(timeout=5)
            try:
                t.change(op, ids=[item["id"]], version=version)
                return op
            except learn_store.Stale:
                return "stale"

        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(review, ("approve", "reject")))
        self.assertEqual(result.count("stale"), 1)
        self.assertEqual(len(t.store.search(t.codex, "默认语言")), int("approve" in result))
