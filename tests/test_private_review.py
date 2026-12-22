"""Scoped integration tests. Synthetic receipts, actual policy, worker and journal."""
import json
import unittest
from unittest.mock import patch

import agent_models
import agent_ledger
import astra_decisions
import draft_review
import private_review
from test_agent_pipeline import USAGE
import test_astra_decisions


def with_plan(decide):
    """Exercise the same structured planning request as the live worker."""
    def reply(provider, model, message):
        if "tool" in message["brain_schema"]["properties"]:
            plan = dict(tool="inspect_turn", focus="C1", goal="support")
            return agent_models.Reply(plan, USAGE, model.model)
        return decide(provider, model, message)
    return reply


class Review(unittest.TestCase):
    def setUp(self):
        self.lab = lab = test_astra_decisions.Delegation()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        lab.delegate()
        self.store, self.who = lab.store, lab.who

    def deliver(self, proof):
        return draft_review.tick(self.lab.queue, delivery=(self.who, proof, self.lab.turns))

    def status(self, proof):
        with self.store.db() as db:
            return astra_decisions.review_status(db, self.who, proof["id"])

    def allow_retry(self):
        with self.store.db(True) as db:
            db.execute("UPDATE astra_review_log SET ready=0 WHERE state='retry'")

    def vote(self, action, ground, target="none", **votes):
        @with_plan
        def reply(_, model, message):
            self.context = json.loads(message["text"])
            choices = {}
            for ref in self.context["claims"]:
                key = votes.get(ref, "conflict" if action == "reject" else "ok")
                choices[ref] = key
                choices["U_" + ref] = "U0" if key == "absent" else "U1"
            return agent_models.Reply(dict(action=action, ground=ground, target=target, **choices), USAGE, model.model)
        self.lab.call.side_effect = reply

    def test_timeout_retry_and_no_replay(self):
        p = self.lab.receipt(title="权限页面", body="希望更新权限申请界面的配色。")
        self.assertTrue(astra_decisions.tick(self.lab.queue))
        self.assertEqual(self.status(p)["state"], "pending")
        self.lab.call.side_effect = agent_models.CallError("timeout", transport="connect")
        self.assertTrue(self.deliver(p))
        self.assertTrue(self.status(p)["retryable"])
        self.assertFalse(self.deliver(p))
        with self.store.db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM astra_dispositions").fetchone())
            self.assertEqual(tuple(db.execute("SELECT status,revision FROM notes").fetchone()), ("draft", 1))
        self.allow_retry()
        self.vote("accept", "explicit")
        self.assertTrue(self.deliver(p))
        self.assertEqual(self.context["user_context"][0]["user"], self.lab.turns[0]["text"])
        self.assertEqual(self.status(p)["state"], "active")
        self.assertTrue(self.status(p)["model"])
        self.assertFalse(self.deliver(p))
        self.assertEqual(self.lab.call.call_count, 3)
        self.assertEqual(["tool" in call.args[2]["brain_schema"]["properties"]
                          for call in self.lab.call.call_args_list], [True, True, False])
        with self.store.db() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT status FROM agent_ledger ORDER BY seq")],
                             ["error", "ok", "ok"])
            self.assertNotIn(self.lab.turns[0]["text"], str([tuple(r) for r in db.execute(
                "SELECT * FROM astra_review_log")]))
            self.assertEqual(tuple(db.execute("SELECT scope,status,revision FROM notes").fetchone()),
                             ("private","active",2))

    def test_missing_then_budget_then_approved(self):
        p = self.lab.receipt()
        missing = dict(p, evidence="missing", supported=False, context_hash="")
        self.assertTrue(draft_review.tick(self.lab.queue, delivery=(self.who, missing, None)))
        self.assertEqual(self.status(p)["outcome"], "evidence")
        self.allow_retry()
        with patch("agent_policy.admit", side_effect=agent_ledger.BudgetExceeded):
            self.assertTrue(self.deliver(p))
        self.lab.call.assert_not_called()
        self.assertEqual(self.status(p)["outcome"], "budget")
        self.allow_retry()
        self.vote("accept", "explicit")
        self.assertTrue(self.deliver(p))
        self.assertEqual(self.status(p)["state"], "active")

    def test_model_bound_duplicate(self):
        first = self.lab.receipt("first")
        self.vote("accept", "explicit")
        self.assertTrue(self.deliver(first))
        other = self.lab.receipt("other")
        self.vote("duplicate", "equivalent", "R1")
        self.assertTrue(self.deliver(other))
        self.assertEqual(len(self.context["history"]), 1)
        self.assertNotIn(first["id"], str(self.context))
        self.assertEqual(self.status(other)["state"], "merged")
        self.assertEqual(self.status(other)["related_id"], first["id"])
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM notes WHERE status='active'").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM notes WHERE scope='shared'").fetchone()[0],0)

    def test_unknown_reference_and_revoke(self):
        self.assertIsNone(private_review.verdict(dict(action="merge",ground="extension",target="R9"), {}))
        p = self.lab.receipt()
        @with_plan
        def withdrawn(_, model, message):
            with self.store.db(True) as db:
                draft_review.configure(db,self.who,self.lab.queue,False)
            choices = {k: v for ref in json.loads(message["text"])["claims"]
                       for k, v in ((ref, "ok"), ("U_" + ref, "U1"))}
            return agent_models.Reply(dict(action="accept",ground="explicit",target="none", **choices), USAGE, model.model)
        self.lab.call.side_effect = withdrawn
        self.assertTrue(self.deliver(p))
        self.assertEqual(self.status(p)["outcome"], "revoked")
        with self.store.db() as db:
            self.assertEqual(tuple(db.execute("SELECT status,revision FROM notes").fetchone()),("draft",1))

    def test_ambiguous_timeout_reconciles_before_send(self):
        import review_journal
        p = self.lab.receipt()
        self.lab.call.side_effect = agent_models.CallError("timeout", transport="read")
        self.assertTrue(self.deliver(p))
        self.assertEqual(self.status(p)["outcome"], "uncertain")
        self.assertFalse(self.deliver(p))
        with self.store.db(True) as db:
            job = review_journal.last(db,self.who,p["id"])["job"]
            self.assertFalse(review_journal.reconcile(db,self.who,"other",confirmed=True))
            self.assertTrue(review_journal.reconcile(db,self.who,job,confirmed=True))
            self.assertFalse(review_journal.reconcile(db,self.who,job,confirmed=True))
        self.vote("reject", "contradicted")
        self.assertTrue(self.deliver(p))
        self.assertEqual(self.status(p)["state"], "archived")
        self.assertEqual(self.status(p)["outcome"], "reject")

    def test_summary_scope_is_never_a_user_grant(self):
        import review_evidence
        for text in ("按用户要求调整按钮，不涉及成员权限或共享范围变更。",
                     "要求区分两个入口，不授权修改账户权限或自动共享。"):
            self.assertTrue(review_evidence.summary_safe(dict(title="测试", body=text)))
        for text in ("不要记忆，不涉及成员权限或共享范围变更。","不授权对外共享。",
                     "仅限本地，不涉及身份、权限或共享授权变更。", "不要交给外部模型，不准外发。"):
            self.assertFalse(review_evidence.summary_safe(dict(title="测试", body=text)))

    def test_reported_retry_reselects_latest_only(self):
        from test_agent_lookup import record

        note = self.lab.save("青枫周报", "周报按周一开始分组。", status="draft", scope="private",
                             kind="decision", record=record("反馈希望周报从周一开始分组。", stage="proposed"))
        p = {"id": note["id"]}
        self.lab.call.side_effect = agent_models.CallError("timeout", transport="connect")
        self.assertTrue(astra_decisions.tick(self.lab.queue))
        self.assertTrue(self.status(p)["retryable"])
        self.assertFalse(astra_decisions.tick(self.lab.queue))
        self.allow_retry()
        self.lab.call.side_effect = lambda _, m, msg: agent_models.Reply({"decision": "accept"}, USAGE, m.model)
        self.assertTrue(astra_decisions.tick(self.lab.queue))
        self.assertEqual(self.status(p)["state"], "active")
        self.assertFalse(astra_decisions.tick(self.lab.queue))
        with self.store.db() as db:
            self.assertEqual([r[0] for r in db.execute(
                "SELECT state FROM astra_review_log WHERE target=? ORDER BY attempt", (note["id"],))],
                ["retry", "final"])

    def test_owner_history_prioritizes_new_receipt_over_local_archive(self):
        import review_journal
        from memory import new_id

        p = self.lab.receipt()
        uid = p["id"]
        with self.store.db(True) as db:
            note = dict(db.execute("SELECT * FROM notes WHERE id=?", (uid,)).fetchone())
            note.update(status="archived", revision=2)
            self.store._write_revision(db, dict(self.lab.admin, client="Recall 本地终审", id=""), note, None)
            db.execute("INSERT INTO astra_dispositions VALUES(?,?,?,?,?,?,?,?,?)",
                       (*self.who, "draft", uid, 1, "restricted", "", "", 1))
            review_journal.start(db, self.who, uid, 2, new_id(), waiting=True)
            owner = dict(private=True, project=self.who[0], user=self.who[1])
            def receipt():
                result = astra_decisions.history(db, owner, {uid:note})["items"]
                self.assertEqual(len(result), 1)
                return result[0]
            self.assertEqual(receipt()["state"], "pending")
            job = new_id()
            review_journal.start(db, self.who, uid, 2, job)
            review_journal.finish(db, job, "protected")
            self.assertEqual(receipt()["state"], "failed")
            self.assertEqual(receipt()["reason"], review_journal.WAIT["protected"])
            self.assertNotIn("body", receipt())
            self.assertFalse(astra_decisions.history(db, dict(owner, private=False), {uid:note}))

    def test_verified_receipt_reaches_paired_client(self):
        import pending_drafts

        p = self.lab.receipt(title="工作区颜色", body="希望区分两个工作区的颜色。")
        who = self.lab.writer
        self.assertEqual(pending_drafts.status(self.store, who, p["id"])["state"], "pending")
        self.vote("accept", "explicit")
        self.assertTrue(self.deliver(p))
        reviewed = pending_drafts.status(self.store, who, p["id"])
        self.assertEqual((reviewed["state"], reviewed["outcome"], reviewed["revision"]),
                         ("active", "accept", 2))
        self.assertEqual(reviewed["model"], self.lab.call.call_args.args[1].model)
        self.assertNotIn(self.lab.turns[0]["text"], str(reviewed))
        self.assertEqual(self.store.read(who, p["id"])["id"], p["id"])
        with self.assertRaises(LookupError):
            pending_drafts.read(self.store, who, p["id"])

    def test_interrupt_requires_reconciliation_and_snapshot_strips_receipt(self):
        import review_journal
        import snapshots
        from memory import new_id

        p = self.lab.receipt()
        with self.store.db(True) as db:
            self.assertEqual(draft_review.register(db, self.who, self.lab.queue, [p]), 1)
            review_journal.start(db, self.who, p["id"], 1, new_id())
            review_journal.recover(db)
            self.assertFalse(review_journal.due(db, self.who, p["id"], 1))
            self.assertEqual(review_journal.status(db, self.who, p["id"])["outcome"], "interrupted")
            db.execute("SAVEPOINT exported_copy")
            try:
                stripped = snapshots._automation(db, clear=True)
                for name in ("astra_review_log", "draft_checks", "draft_access", "sota_review_choice",
                             "astra_project_runs", "astra_project_steps", "astra_project_scans"):
                    self.assertIn(name, stripped)
                    self.assertFalse(db.execute("SELECT 1 FROM " + name).fetchone())
                db.execute("CREATE TABLE draft_unknown(value)")
                with self.assertRaises(ValueError):
                    snapshots._automation(db, clear=True)
            finally:
                db.execute("ROLLBACK TO exported_copy")
                db.execute("RELEASE exported_copy")
            self.assertIsNotNone(review_journal.last(db, self.who, p["id"]))


class DispatchBoundary(unittest.TestCase):
    def test_authority_rechecked_before_any_request(self):
        from test_agent_pipeline import PROVIDERS

        model = PROVIDERS["astra"]
        message = dict(system="fixture", text="synthetic")
        with patch.object(agent_models, "Vault") as vault, patch.object(agent_models.httpx, "Client") as client:
            def stopped():
                raise PermissionError("synthetic")

            trace = {}
            result = astra_decisions._call(model, message, check=stopped, trace=trace)
            self.assertIsNone(result)
            self.assertEqual(trace["hold"], "revoked")
            vault.assert_not_called()
            checks = []

            def stop_at_send():
                checks.append(True)
                if len(checks) == 2:
                    stopped()

            self.assertIsNone(astra_decisions._call(model, message, check=stop_at_send))
            self.assertEqual(len(checks), 2)
            vault.return_value.model_headers.assert_called_once()
            client.return_value.__enter__.return_value.stream.assert_not_called()
            agent_models._verify_dispatch()
            self.assertEqual(len(checks), 2)
