"""Synthetic paired owner, real queue and ledger, mock completions."""
from unittest import TestCase

import curator_models
import managed_evidence as evidence
import managed_learning as managed
import test_managed_learning as fixture
from file_guard import local_scan


class Consultation(TestCase):
    who = fixture.ManagedLearning.who
    proof = fixture.ManagedLearning.proof
    for name in ("setUp", "mode", "save", "key", "reply"):
        locals()[name] = getattr(fixture.ManagedLearning, name)

    def test_pair_is_once_only_and_never_auto_accepted(self):
        self.mode("managed")

        def card(title, body):
            n = self.save(title, body)
            with self.store.db() as db, local_scan():
                event = fixture.events.lookup(db, self.who, n["id"], 1)
                row = evidence.source(db, self.who, event, evidence.weights(db, self.who))
                return dict(row, metadata=False, branch=evidence.branch(row), bucket="fact")

        a = card("琥珀报表字段规范", "琥珀报表字段规范要求保留序号。")
        b = card("导出功能", "导出依赖《琥珀报表字段规范》。")
        c = card("端口配置", "山茶服务端口为7201。")
        d = card("运行设置", "山茶服务端口为7301。")

        def consult(x, y):
            with self.store.db(True) as db, local_scan():
                return curator_models.consult(db, self.who, self.queue, x, y)

        self.assertEqual(consult(a, dict(b, metadata=True)), "skip")
        self.assertEqual(consult(a, dict(b, revision=2)), "skip")
        self.assertEqual(consult(a, b), "queued")
        self.assertEqual(consult(b, a), "queued")
        self.call.assert_not_called()
        self.assertTrue(managed.batch(self.queue, True))
        self.assertEqual(self.call.call_args.args[0], "flash")
        with self.store.db(True) as db:
            task, = managed.suggestions(db, self.who, self.queue)["items"]
            self.assertEqual(task["state"], "pending")
            managed.review(db, self.who, self.queue, task["job"], "accept")
        self.assertEqual(consult(b, a), "accepted")
        with self.store.db(True) as db:
            managed.review(db, self.who, self.queue, task["job"], "undo")
        self.assertEqual(consult(a, b), "declined")

        self.assertEqual(consult(c, d), "queued")
        self.call.side_effect = fixture.models.CallError("timeout")
        self.assertTrue(managed.batch(self.queue, True))
        self.assertEqual(self.call.call_args.args[0], "astra")
        self.assertEqual(consult(d, c), "skip")
        self.assertFalse(managed.batch(self.queue, True))
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM agent_ledger").fetchone()[0], 2)
        self.assertEqual(self.call.call_count, 2)
