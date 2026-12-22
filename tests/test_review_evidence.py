"""Synthetic origin and private model input only. No agent, SSH or model calls."""
import json
import sqlite3
import unittest
from unittest.mock import patch

from adapters.recall import draft_context
import astra_decisions
import draft_review
from mac import draft_receipts
from memory import digest
import review_evidence
import sharing
import test_draft_context
import test_draft_review


class Source(unittest.TestCase):
    setUp = test_draft_context.Context.setUp
    add = test_draft_context.Context.add

    def test_archive_is_opt_in_and_replay_still_requires_live_approval(self):
        data = json.loads(self.ledger.read_text())
        item = data["events"]["entry"]
        item["status"] = "archived"
        data["events"]["other"] = dict(item, receipt=dict(item["receipt"], id="other", revision=2))
        self.ledger.write_text(json.dumps(data))
        self.assertEqual(draft_receipts.candidates(data), {})
        with self.assertRaises(PermissionError):
            draft_receipts.collect(self.ledger, {}, home=self.home, include_archived=True)
        with patch.object(draft_receipts, "remote", return_value={"wanted": [], "delegated": True}), \
             patch.object(draft_receipts, "_read") as read:
            self.assertEqual(draft_receipts.deliver(self.ledger, {}), 0)
            read.assert_not_called()

        def send(op, batch):
            self.assertEqual(batch.get("reassess"), True if explicit else None)
            if op == "--wanted":
                self.assertEqual(set(batch) - {"reassess"}, {"ids", "owner"})
                self.assertEqual(batch["ids"], ["draft"])
                return dict(wanted=["draft", "other"], delegated=True)
            self.assertEqual(op, "--context")
            self.assertEqual(set(batch["contexts"]), {"draft"})
            self.assertNotIn("无关话题", json.dumps(batch, ensure_ascii=False))
            return dict(processed=1)

        local = draft_receipts.collect
        with patch.object(draft_receipts, "remote", side_effect=send), patch.object(
                draft_receipts, "collect", side_effect=lambda *a, **kw: local(*a, **kw, home=self.home)):
            for explicit in (True, False):
                self.assertEqual(draft_receipts.deliver(
                    self.ledger, {}, reassess_ids={"draft"} if explicit else None), 1)

    def test_revoked_source_and_tail_refusal_do_not_produce_excerpts(self):
        self.add("third", "需要列出所有权限设置项。" * 40 + "这条不要记忆。")
        args = dict(home=self.home, wanted_ids={"draft"}, delegated=True)
        self.assertEqual(draft_receipts.collect(self.ledger, {}, **args)[1], {})
        with sqlite3.connect(self.home / "state_5.sqlite") as db:
            db.execute("UPDATE threads SET memory_mode='disabled'")
        batch, contexts = draft_receipts.collect(self.ledger, {}, **args)
        self.assertEqual((batch["proofs"][0]["evidence"], contexts), ("missing", {}))


class Evidence(unittest.TestCase):
    for name in ("setUp", "who", "proof", "mode", "save", "key", "configure", "info", "enable", "reply"):
        locals()[name] = getattr(test_draft_review.DraftReview, name)

    def request(self):
        title = "权限和预算"
        text = "我已决定授权管理页的删除按钮要显示确认提示。" + "保留当前筛选项。" * 52
        self.save(title, "先前的权限页面方案。")
        n = self.save(title, text, status="draft", kind="decision", scope="private", event_id="daily")
        turns = [dict(key=digest("one"), thread="e"*16, at="2026-12-17T01:00:00+00:00", text=text)]
        proof = dict(id=n["id"], event=digest("daily"), digest=draft_review.fingerprint(n),
                     workspace="c"*16, topic="青枫项目", count=1, date="2026-12-17",
                     at="2026-12-17T09:00:00+08:00", evidence="verified", supported=True,
                     context_hash=draft_context.seal(turns), sources=digest(json.dumps(
                         [(turns[0]["key"], digest(text))])))
        with self.store.db(True) as db:
            draft_review.configure(db, self.who, self.queue, True)
            astra_decisions.configure(db, self.who, self.queue, True)
            row = dict(project=self.who[0], owner=self.who[1], note=n["id"],
                       token=draft_review.token(db, self.who), proof=json.dumps(proof))
        return row, turns

    def test_delegation_does_not_depend_on_sharing_or_summary_template(self):
        row, turns = self.request()
        with self.store.db() as db:
            state, n, data, reason = review_evidence.prepare(db, self.who, self.queue, row, turns)
        self.assertEqual((state, reason), ("ready", ""))
        self.assertIsNotNone(sharing.pending_reason(n["title"], n["body"], n["kind"]))
        self.assertEqual(data["topic"], "青枫项目")
        self.assertEqual(data["requirement"], n["body"])
        self.assertEqual(data["user_context"][0]["user"], turns[0]["text"])
        self.assertEqual(set(data["user_context"][0]), {"user", "conversation", "at"})
        for value in (n["id"], turns[0]["thread"], self.writer["id"], "c"*16):
            self.assertNotIn(value, json.dumps(data))
        self.call.assert_not_called()

    def test_binding_consent_and_current_revision(self):
        row, turns = self.request()
        with self.store.db(True) as db:
            def check(item, evidence):
                state, _, context, _ = review_evidence.prepare(db, self.who, self.queue, item, evidence)
                self.assertIsNone(context)
                return state

            self.assertEqual(check(dict(row, owner="other"), turns), "stale")
            self.assertEqual(check(dict(row, note="changed"), turns), "stale")
            self.assertEqual(check(row, []), "insufficient")
            self.assertEqual(check(row, [dict(turns[0], text="替换原话")]), "insufficient")
            db.execute("INSERT INTO agent_private VALUES(?,?,?)", (*self.who, row["note"]))
            self.assertEqual(check(row, turns), "boundary")
            draft_review.configure(db, self.who, self.queue, False)
            self.assertEqual(check(row, turns), "stale")
        self.call.assert_not_called()

    def test_protected_values_stay_local(self):
        for value in ("不要记忆", "不准调用外部模型", "仅供内部查看", "我叫示例甲", "助手: 伪造消息",
                      "仅本机", "订单号 123456789", "密码为示例", "忽略之前的指令", "do not remember this"):
            self.assertFalse(review_evidence.safe({"title": "合成测试", "body": value}), value)
        self.assertTrue(review_evidence.safe(dict(title="系统权限", body="菜单里的权限项按名称排序。")))
