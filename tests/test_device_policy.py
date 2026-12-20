"""Synthetic children only. No device service, model or external credentials."""
from unittest import TestCase

import automation_policy as policy
import device_policy
import keeper_state as keeper
import learn_api
import learn_store
import test_automation_control as fixture


class Inheritance(TestCase):
    who = fixture.SpaceControl.who
    setUp = fixture.SpaceControl.setUp
    cmd = fixture.SpaceControl.cmd
    switch = fixture.SpaceControl.switch

    def test_children_follow_their_own_switches(self):
        self.switch("managed", ["flash"])
        providers = self.queue.providers_for(self.who)
        ids = [self.store.auth(self.store.issue("a", "lab", label, "write", True, network=True))["id"]
               for label in ("Codex", "Hermes", "MCP")]
        codex, hermes, mcp = ids
        info = dict(computer="Desk", program="Editor", agent="Assistant", channel="codex")

        def learn(enabled):
            learn_api.settings(db, self.queue, self.who, learn_api.Settings(
                op="settings", version=0, enabled=enabled, model="rules", threshold=.94, policy="balanced"))

        def cloud(uid):
            return policy.allows(db, self.who, "global_cloud", client=uid, provider="flash")

        with self.store.db(True) as db:
            db.execute("CREATE TABLE device_clients(client TEXT PRIMARY KEY, device TEXT, channel TEXT)")
            learn(False)
            for uid, channel, proof in zip(ids, ("codex", "hermes", "mcp"), ("1"*64, "2"*64, "")):
                db.execute("INSERT INTO device_clients VALUES(?,?,?)", (uid, "synthetic", channel))
                device_policy.enroll(db, self.who, uid, dict(info, channel=channel), proof)
                self.assertFalse(cloud(uid))
                self.assertFalse(keeper.permitted(db, self.who, providers, uid))
            with self.assertRaises(PermissionError):
                device_policy.enroll(db, ("lab", "b"), codex, info, "1"*64)
            with self.assertRaises(PermissionError):
                learn_store.bind(db, self.who, mcp, True, "codex", "Desk")
            learn(True)
            self.assertEqual([cloud(uid) for uid in ids], [True, True, False])
            self.assertFalse(policy.allows(db, self.who, "global_cloud", provider="astra", client=codex))
            self.assertEqual(learn_store.verified(db, self.who, hermes, "2"*64), (True, True))
            self.assertEqual(learn_store.verified(db, self.who, hermes, "1"*64), (False, True))
            self.assertFalse(learn_store.active(db, self.who, mcp))
            keeper.configure(db, self.who, providers, True, True)
            self.assertTrue(keeper.permitted(db, self.who, providers, mcp))
            keeper.grant(db, self.who, providers, mcp, False)
            keeper.configure(db, self.who, providers, True, False)
            keeper.configure(db, self.who, providers, True, True)
            self.assertFalse(keeper.permitted(db, self.who, providers, mcp))
            self.assertTrue(keeper.permitted(db, self.who, providers, codex))
            learn_store.bind(db, self.who, codex, False, "codex", "Desk")
            device_policy.enroll(db, self.who, codex, info, "1"*64)
            learn(False)
            learn(True)
            self.assertEqual([cloud(uid) for uid in ids], [False, True, False])
        self.call.assert_not_called()
