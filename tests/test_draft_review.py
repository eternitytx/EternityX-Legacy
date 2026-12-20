"""Only synthetic messages. No real ledger, network, or credentials."""

import unittest
import json
import unicodedata

import test_daily_full
from test_agent_pipeline import USAGE

import draft_review as dr
from agent_models import Reply
from memory import digest


class DraftReview(unittest.TestCase):
    for name in ("who", "proof", "mode", "save", "key", "configure", "info", "enable", "reply"):
        locals()[name] = getattr(test_daily_full.DailyReading, name)

    def setUp(self):
        test_daily_full.DailyReading.setUp(self)
        with self.store.db(True) as db:
            db.execute("UPDATE learn_clients SET channel='codex' WHERE client=?", (self.writer["id"],))
        self.mode("managed")
        self.enable()
        self.call.side_effect = lambda provider, model, message: Reply(
            {"decision": "approve", "reason": ""}, USAGE, model.model
        )

    def receipt(self, event="event", title="阿尔法筛选", body="希望新增品牌筛选功能。"):
        self.n = self.save(
            title,
            "2026-12-17，Codex 项目需求「" + title + "」。" + body,
            status="draft",
            scope="private",
            kind="decision",
            event_id=event,
        )
        self.turns = [dict(key=digest(event), thread="a"*16, at="2026-12-17T01:00:00+00:00",
                           text=unicodedata.normalize("NFKC", body))]
        return {
            "id": self.n["id"],
            "digest": dr.fingerprint(self.n),
            "event": digest(event),
            "workspace": "a" * 16,
            "count": 1,
            "date": "2026-12-17",
            "at": "2026-12-17T09:00:00+08:00",
            "sources": digest(json.dumps(sorted((t["key"], digest(t["text"])) for t in self.turns))),
            "evidence": "verified",
            "context_hash": dr.draft_context.seal(self.turns),
            "supported": True,
            "topic": "阿尔法",
        }

    def enqueue(self, p):
        with self.store.db(True) as db:
            dr.configure(db, self.who, self.queue, True)
        delivery = (self.who, p, self.turns)
        self.assertTrue(dr.tick(self.queue, delivery=delivery))
        self.assertFalse(dr.tick(self.queue, delivery=delivery))
        self.assertFalse(dr.tick(self.queue))
        return self.store.state(self.admin)["draft_reviews"][0]["state"]

    def test_activate_restore_and_no_replay(self):
        p = self.receipt()
        with self.store.db(True) as db:
            self.assertEqual(dr.register(db, self.who, self.queue, [p]), 0)
            dr.configure(db, self.who, self.queue, True)
            self.assertEqual(dr.register(db, self.who, self.queue, [dict(p, event="bad")]), 0)
        self.assertEqual(self.enqueue(p), "approved")
        self.assertEqual(self.store.state(self.admin)["notes"][0]["status"], "active")
        with self.store.db(True) as db:
            self.assertEqual(dr.anchors(db, db.execute("SELECT * FROM notes")), {p["id"]: "阿尔法"})
        self.store.save(self.admin, {"id": p["id"], "revision": 2, "restore": 1})
        self.assertFalse(self.store.state(self.admin)["draft_reviews"])
        with self.store.db(True) as db:
            self.assertEqual(dr.register(db, self.who, self.queue, [p]), 0)
        self.assertEqual(self.call.call_count, 1)

    def test_discovery_grows_and_respects_exclusion(self):
        import project_discovery as d

        def overview():
            return d.manage(self.store, self.admin, d.Action(op="overview"))

        d.manage(self.store, self.admin, d.Action(op="enable", version=overview()["version"]))
        for i, title in enumerate(["阿尔法筛选", "阿尔法导航"]):
            p = self.receipt(str(i), title, ["希望新增品牌筛选功能。", "顶部菜单默认保持展开。"][i])
            self.assertEqual(self.enqueue(p), "approved")
            d.tick(self.store)
            self.assertEqual(overview()["groups"][0]["active"], i + 1)
        d.manage(self.store, self.admin, d.Action(op="reject", version=overview()["version"], ids=[p["id"]]))
        self.assertEqual(overview()["groups"][0]["active"], 1)

    def test_manual(self):
        self.assertEqual(self.enqueue(self.receipt(title="申请权限")), "protected")
        self.assertEqual(self.enqueue(dict(self.receipt("few"), supported=False, evidence="oversize", context_hash="")), "insufficient")
        self.save("阿尔法筛选", "原先的决定。")
        self.assertEqual(self.enqueue(self.receipt("conflict")), "conflict")
        self.call.assert_not_called()

    def test_wrong_model_and_unavailable(self):
        self.call.side_effect = lambda *args: Reply({"decision": "approve", "reason": ""}, USAGE, "wrong")
        self.assertEqual(self.enqueue(self.receipt()), "failed")
        self.call.side_effect = TimeoutError()
        self.assertEqual(self.enqueue(self.receipt("other")), "failed")
        self.assertEqual(self.call.call_count, 2)

    def test_local_only(self):
        p = self.receipt()
        with self.store.db(True) as db:
            db.execute("INSERT INTO agent_private VALUES(?,?,?)", (*self.who, p["id"]))
        self.assertEqual(self.enqueue(p), "boundary")
        self.call.assert_not_called()

    def test_withdraw_while_running(self):
        def withdraw(provider, model, message):
            with self.store.db(True) as db:
                dr.configure(db, self.who, self.queue, False)
            return Reply({"decision": "approve", "reason": ""}, USAGE, model.model)

        self.call.side_effect = withdraw
        self.assertEqual(self.enqueue(self.receipt()), "stale")
        self.assertEqual(self.store.state(self.admin)["notes"][0]["status"], "draft")

    def test_duplicate(self):
        self.assertEqual(self.enqueue(self.receipt()), "approved")
        self.assertEqual(self.enqueue(self.receipt("copy")), "duplicate")
        self.assertEqual(self.call.call_count, 1)

    def test_explicit_recheck_is_scoped_idempotent_and_preserves_result(self):
        p = self.receipt()
        reason = "请确认筛选功能仅用于移动端还是所有终端。"
        previous = self.call.side_effect
        self.call.side_effect = lambda _, m, msg: Reply({"decision":"manual", "reason":reason}, USAGE, m.model)
        self.assertEqual(self.enqueue(p), "manual")
        self.assertIn("reason", self.call.call_args.args[-1]["brain_schema"]["required"])
        self.assertEqual(self.store.state(self.admin)["draft_reviews"][0]["reason"], reason)
        self.call.side_effect = previous
        with self.store.db(True) as db:
            old = db.execute("SELECT job FROM draft_checks").fetchone()[0]
            targets = {p["id"]: old}
            self.assertFalse(dr.recheck(db, self.who, self.queue, {p["id"]:"wrong"}))
            jobs = dr.recheck(db, self.who, self.queue, targets)
            self.assertNotEqual(jobs[p["id"]], old)
            self.assertFalse(dr.recheck(db, self.who, self.queue, targets))
        self.assertTrue(dr.tick(self.queue))
        self.assertFalse(dr.tick(self.queue))
        self.assertEqual(self.call.call_count, 1)
        with self.store.db(True) as db:
            results = list(db.execute("SELECT state,reason FROM draft_results ORDER BY changed"))
            self.assertEqual(tuple(results[0]), ("manual", reason))
            self.assertEqual(results[1][0], "insufficient")
            self.assertIn("上下文", results[1][1])
            self.assertFalse(dr.recheck(db, self.who, self.queue, targets))

    def test_recheck_cannot_revive_changed_or_revoked_notes(self):
        p = self.receipt(title="申请权限")
        self.assertEqual(self.enqueue(p), "protected")
        self.assertIn("权限", self.store.state(self.admin)["draft_reviews"][0]["reason"])
        payload = {k:self.n[k] for k in ("id","revision","title","body","kind","scope")}
        self.store.save(self.admin, dict(payload, status="archived"))
        with self.store.db(True) as db:
            targets = dict(db.execute("SELECT note,job FROM draft_checks"))
            self.assertFalse(dr.recheck(db, self.who, self.queue, targets))
            dr.configure(db, self.who, self.queue, False)
            with self.assertRaises(PermissionError):
                dr.recheck(db, self.who, self.queue, targets)
        self.call.assert_not_called()

    def test_blocked_and_sparse_reasons(self):
        self.assertIn("外部", dr._boundary_reason("普通需求", "网页内容：按钮样式"))
        p = dict(self.receipt(), context_hash="0"*64)
        self.assertEqual(self.enqueue(p), "insufficient")
        self.assertIn("上下文", self.store.state(self.admin)["draft_reviews"][0]["reason"])
        self.call.assert_not_called()

    def test_malformed_verdict_fails_closed(self):
        for bad in ({"decision":"approve"}, {"decision":"approve","reason":"疑点"},
                    {"decision":"manual","reason":""}, {"decision":"manual","reason":"<img src=abc>"},
                    {"decision":"manual","reason":"a"*200}, {"decision":"manual","reason":None}):
            self.assertEqual(dr.verdict(bad)[0], "failed")

    def test_verified_correction_only_in_model_input(self):
        p = self.receipt(body="仅展示收藏分类。")
        self.turns[0]["text"] = "修改前面的要求,默认只展示我收藏的分类。"
        self.turns.insert(0, dict(key=digest("older"), thread="a"*16, at="2026-12-17T00:05:00+00:00",
                                  text="先默认显示所有分类。"))
        p.update(count=2, context_hash=dr.draft_context.seal(self.turns),
                 sources=digest(json.dumps(sorted((t["key"],digest(t["text"])) for t in self.turns))))
        with self.store.db(True) as db:
            dr.configure(db, self.who, self.queue, True)
            self.assertEqual(dr.wanted(db, self.who, self.queue, [p["id"]]), [p["id"]])
        self.assertEqual(self.enqueue(p), "approved")
        data = json.loads(self.call.call_args.args[-1]["text"])
        self.assertEqual([t["user"] for t in data["user_context"]], [t["text"] for t in self.turns])
        self.assertEqual(set(data["user_context"][0]), {"user","conversation","at"})
        with self.store.db() as db:
            self.assertFalse(dr.wanted(db, self.who, self.queue, [p["id"]]))
            saved = json.loads(db.execute("SELECT proof FROM draft_checks").fetchone()[0])
            self.assertEqual(saved, p)
        self.assertTrue(self.store.state(self.admin)["draft_reviews"][0]["contextual"])

    def test_evidence_changed_during_call(self):
        def change(_, model, message):
            self.turns.clear()
            return Reply({"decision": "approve", "reason": ""}, USAGE, model.model)
        self.call.side_effect = change
        self.assertEqual(self.enqueue(self.receipt()), "stale")

    def test_short_unresolved_confirmation(self):
        self.assertEqual(self.enqueue(self.receipt(body="可以。")), "insufficient")
        self.call.assert_not_called()

    def test_rollout_to_model_and_revision(self):
        import test_draft_context
        from mac import draft_receipts
        case = test_draft_context.Context()
        self.addCleanup(case.doCleanups)
        case.setUp()
        event = "codex-daily-" + "a"*64
        self.receipt(event, title="收藏", body="只显示收藏分类。")
        ledger = json.loads(case.ledger.read_text())
        record = ledger["events"]["entry"]
        record["receipt"]["id"] = self.n["id"]
        record["payload"]["body"] = self.n["body"]
        case.ledger.write_text(json.dumps(ledger))
        batch, contexts = draft_receipts.collect(case.ledger, {}, wanted_ids={self.n["id"]}, home=case.home)
        self.turns = contexts[self.n["id"]]
        self.assertEqual(self.enqueue(batch["proofs"][0]), "approved")
        message = json.loads(self.call.call_args.args[-1]["text"])
        self.assertEqual(message["verified_messages"], 2)
        self.assertIn("只显示收藏分类", message["user_context"][1]["user"])
        self.assertEqual(self.store.state(self.admin)["notes"][0]["revision"], 2)
