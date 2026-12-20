"""Private derived links, never model-authored approvals or changes to notes."""
import json
from unittest import TestCase

import agent_models
import automation_hold
import evolution
import managed_learning as managed
import test_daily_full as fixtures


class AutoReview(TestCase):
    for name in ("setUp", "who", "proof", "mode", "save", "key", "configure", "info",
                 "enable", "tick", "seed"):
        locals()[name] = getattr(fixtures.DailyReading, name)

    kind = "supplement"

    def reply(self, provider, model, message):
        rows = json.loads(message["text"])["rows"]
        self.assertEqual(len(rows), 2)
        pair = dict(kind=self.kind, left=1, a=1, right=2, b=1)
        return agent_models.Reply(dict(pairs=[pair]), fixtures.USAGE, model.model)

    def process(self):
        self.seed(self.admin)
        self.enable()
        self.tick()
        self.assertTrue(managed.batch(self.queue, True))

    def test_link_visible_on_graph_without_user_decision_and_revocable(self):
        self.process()
        with self.store.db(True) as db:
            previous = list(map(tuple, db.execute("SELECT * FROM notes ORDER BY id")))
            page = managed.suggestions(db, self.who, self.queue, bucket="manual")
            self.assertEqual(page["total"], 0)
            self.assertEqual(page["counts"], dict(manual=0, automatic=1, accepted=0))
            item, = managed.suggestions(db, self.who, self.queue, bucket="automatic")["items"]
            job = item["job"]
            self.assertEqual(item["state"], "pending")
            self.assertTrue(item["effect"]["automatic"])
            import keeper
            graph = keeper.command(self.queue, self.admin, {"op": "graph.snapshot"})
            edge, = [e for e in graph["edges"] if e["status"] == "automatic"]
            self.assertEqual(edge["relation"], "supplement")
            self.assertNotIn("refs", edge)
            self.assertNotIn("evidence", edge)
            self.assertEqual(evolution.reviewed(db, self.admin, self.queue)[job], item["effect"])
            self.assertFalse(evolution.reviewed(db, self.writer, self.queue))
            self.assertFalse(managed.suggestions(db, ("lab","b"), self.queue)["total"])
            self.assertFalse(evolution.reviewed(db, self.admin, self.queue, jobs=["0"*32]))
            managed.review(db, self.who, self.queue, job, "dismiss_link")
            self.assertFalse(evolution.reviewed(db, self.admin, self.queue))
            self.assertFalse(managed.suggestions(db, self.who, self.queue)["total"])
            self.assertEqual(previous, list(map(tuple, db.execute("SELECT * FROM notes ORDER BY id"))))
        self.call.assert_called_once()

    def test_duplicate_is_a_hint_and_tracks_authority(self):
        self.kind = "duplicate"
        self.process()
        with self.store.db(True) as db:
            item, = managed.suggestions(db,self.who,self.queue)["items"]
            self.assertIn("疑似重复", item["effect"]["label"])
            automation_hold.set_paused(db,self.who,daily=True,paused=True)
            self.assertFalse(evolution.reviewed(db,self.admin,self.queue))
            automation_hold.set_paused(db,self.who,daily=True,paused=False)
            self.assertTrue(evolution.reviewed(db,self.admin,self.queue))
            db.execute("UPDATE notes SET revision=revision+1 WHERE id=?", (item["effect"]["refs"][0]["id"],))
            self.assertFalse(evolution.reviewed(db,self.admin,self.queue))
            self.assertFalse(managed.suggestions(db,self.who,self.queue)["total"])
        self.call.assert_called_once()

    def test_conflict_requires_owner(self):
        self.kind = "conflict"
        self.process()
        with self.store.db() as db:
            page = managed.suggestions(db,self.who,self.queue,bucket="manual")
            self.assertEqual(page["counts"], dict(manual=1, automatic=0, accepted=0))
            self.assertFalse(evolution.reviewed(db,self.admin,self.queue))
            self.assertEqual(page["items"][0]["route"],"daily_conflict")

    def test_existing_owner_decision_has_priority(self):
        self.process()
        with self.store.db(True) as db:
            item, = managed.suggestions(db,self.who,self.queue)["items"]
            managed.review(db,self.who,self.queue,item["job"],"accept")
            self.assertEqual(managed.suggestions(db,self.who,self.queue)["counts"]["accepted"],1)
            self.assertNotIn("automatic", evolution.reviewed(db,self.admin,self.queue)[item["job"]])
            managed.review(db,self.who,self.queue,item["job"],"undo")
            self.assertFalse(evolution.reviewed(db,self.admin,self.queue))

    def profile(self):
        from assist import Assistant
        from agent_config import ASTRA_URL
        model = Assistant(ASTRA_URL, "gpt-test-owner", "synthetic")
        self.queue.review_models = {"sota-gpt-test-owner": model}
        return model

    def select(self, slot, automatic=True):
        import automation_api as api
        with self.store.db() as db:
            version = api.settings(db,self.queue,self.who)["settings_version"]
            gen = api.policy.generation(db,self.who)
        cmd = api.StrongReview(op="sota_review",slot=slot,automatic=automatic,
            consent=True,settings_version=version,generation=gen)
        self.assertEqual(api.manage(self.queue,self.admin,cmd)["status"], "ok")
        return cmd

    def test_slot_change_and_old_receipt(self):
        from unittest.mock import patch
        import automation_api as api
        self.seed(self.admin)
        self.enable()
        profile = self.profile()
        cmd = self.select("sota-gpt-test-owner")
        with self.assertRaises(api.records.Stale):
            api.manage(self.queue,self.admin,cmd)
        self.tick()
        with self.assertRaises(api.records.Stale):
            self.select("astra")
        with patch.object(agent_models,"review_complete",return_value=agent_models.Reply(
                dict(pairs=[dict(kind="theme",left=1,a=1,right=2,b=1)]),fixtures.USAGE,profile.model)) as call:
            self.assertTrue(managed.batch(self.queue,True))
            self.assertEqual(call.call_args.args[0],profile)
        self.call.assert_not_called()
        self.select("astra",False)
        with self.store.db() as db:
            card, = managed.suggestions(db,self.who,self.queue,bucket="manual")["items"]
            self.assertEqual(card["model"],profile.model)
            self.assertFalse(evolution.reviewed(db,self.admin,self.queue))
        self.select("astra")
        with self.store.db() as db:
            self.assertTrue(evolution.reviewed(db,self.admin,self.queue))

    def test_lost_grant_and_unregistered_model(self):
        import sota_review
        import automation_api as api
        self.seed(self.admin)
        self.profile()
        with self.assertRaises(api.records.Stale):
            self.select("sota-gpt-test-owner")
        self.enable()
        with self.assertRaises(api.records.Stale):
            self.select("sota-gpt-missing")
        self.select("sota-gpt-test-owner")
        self.queue.review_models.clear()
        with self.store.db() as db:
            self.assertFalse(sota_review.settings(db,self.who,self.queue)["valid"])
            with self.assertRaises(fixtures.agent_tools.Obsolete):
                sota_review.selected(db,self.who,self.queue)
        self.call.assert_not_called()

    def test_different_returned_model_has_no_effect(self):
        from unittest.mock import patch
        self.seed(self.admin)
        self.enable()
        self.profile()
        self.select("sota-gpt-test-owner")
        self.tick()
        with patch.object(agent_models, "review_complete", return_value=agent_models.Reply(
                dict(pairs=[]),fixtures.USAGE,fixtures.agent_tools.ASTRA)):
            self.assertTrue(managed.batch(self.queue,True))
        with self.store.db() as db:
            self.assertFalse(evolution.reviewed(db,self.admin,self.queue))
            self.assertFalse(managed.suggestions(db,self.who,self.queue)["total"])
            self.assertEqual(db.execute("SELECT reason FROM managed_tasks WHERE route='daily_full'").fetchone()[0],"mismatch")
        self.call.assert_not_called()
