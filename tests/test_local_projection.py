"""Synthetic receipt isolation and role separation, no live source access."""
import json
import unittest

from adapters.recall import draft_context
from mac import draft_receipts as source
import review_evidence
import test_draft_context
import test_review_evidence


def wrapper(question, answer, **extra):
    item = dict(questionItemId=json.dumps(["request_user_input_async", "call_synthetic", 0]),
                question=question, answer=answer, **extra)
    return "<send_user_message_question_reply>" + json.dumps(
        [item], ensure_ascii=False) + "</send_user_message_question_reply>"


class Origin(unittest.TestCase):
    setUp = test_draft_context.Context.setUp
    add = test_draft_context.Context.add

    def read(self, delegated=True):
        batch, contexts = source.collect(self.ledger, {}, delegated=delegated, home=self.home)
        return batch["proofs"][0], contexts.get("draft")

    def test_sensitive_question_never_leaves_origin(self):
        self.add("reply", wrapper("要更新密码:wxyz123吗?", "旁路由版仅保留路由功能。"))
        self.assertIsNone(self.read(False)[1])
        proof, turns = self.read()
        self.assertTrue(draft_context.validate(proof, turns, delegated=True))
        self.assertFalse(draft_context.validate(proof, turns))
        self.assertEqual(turns[-1]["question"], draft_context.GAP)
        self.assertEqual(turns[-1]["text"], "旁路由版仅保留路由功能。")
        for word in ("wxyz123", "密码", "call_synthetic", "questionItemId"):
            self.assertNotIn(word, json.dumps([proof, turns], ensure_ascii=False))
        turns[-1]["text"] = "新要求"
        self.assertFalse(draft_context.validate(proof, turns, delegated=True))

    def test_purpose_and_malformed_envelopes_block(self):
        for payload in (wrapper("密码:abc 仅本地", "要求分开展示。"),
                        wrapper("密码:abc 仅对小组可见", "要求分开展示。"),
                        wrapper("身份待核实，密码:abc", "要求分开展示。"),
                        wrapper("提供密码?", "这段不要记忆。"),
                        wrapper("密码:abc", "是"), wrapper("独立问题", "独立回答", role="user"),
                        wrapper("密码:abc", "独立回答") + "改为停用"):
            turn = dict(text=source.norm(payload))
            self.assertEqual(source._local_turn(turn, payload), turn)
            self.assertFalse(draft_context.private_reviewable(turn["text"]))

    def test_whole_field_preserves_correction(self):
        self.add("field", "默认红色。令牌:fakevalue;改为蓝色。")
        proof, turns = self.read()
        self.assertTrue(draft_context.validate(proof, turns, delegated=True))
        self.assertEqual(turns[-1]["text"], "默认红色。〔本地隔离〕;改为蓝色。")
        self.add("refusal", "仅本机。")
        self.assertIsNone(self.read()[1])


class Receiver(unittest.TestCase):
    for name in ("setUp", "who", "proof", "mode", "save", "key", "configure", "info", "enable",
                 "reply", "request"):
        locals()[name] = getattr(test_review_evidence.Evidence, name)

    def test_question_role_and_origin_binding(self):
        row, turns = self.request()
        raw = wrapper("如何调整展示?", "我只需要保留蓝色标签。")
        turns[0] = source._local_turn(dict(turns[0], text=source.norm(raw)), raw)
        proof = json.loads(row["proof"])
        proof.update(sources=source.digest(json.dumps([(turns[0]["key"], source.digest(source.norm(raw)))])),
                     context_hash=draft_context.seal(turns))
        row["proof"] = json.dumps(proof)
        with self.store.db() as db:
            state, _, data, _ = review_evidence.prepare(db, self.who, self.queue, row, turns)
            self.assertEqual(state, "ready")
            item = data["user_context"][0]
            self.assertEqual(item["assistant_question"], "如何调整展示?")
            self.assertEqual(item["user"], "我只需要保留蓝色标签。")
            self.assertNotIn("isolated_hash", json.dumps(data))
            turns[0]["isolated_hash"] = "a" * 64
            row["proof"] = json.dumps(dict(proof, context_hash=draft_context.seal(turns)))
            self.assertEqual(review_evidence.prepare(db, self.who, self.queue, row, turns)[0], "insufficient")
        self.call.assert_not_called()
