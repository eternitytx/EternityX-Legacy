"""Direct global admission checks. Both providers use synthetic fixtures."""
from unittest import TestCase

import automation_policy as policy
import memory_events
import project_briefs
import project_discovery
import test_managed_learning as fixture
import test_existing_scope as existing
from test_agent_pipeline import PROVIDERS


class CloudScope(TestCase):
    who = fixture.ManagedLearning.who
    proof = fixture.ManagedLearning.proof
    setUp = fixture.ManagedLearning.setUp
    key = fixture.ManagedLearning.key
    mode = fixture.ManagedLearning.mode
    save = fixture.ManagedLearning.save
    reply = fixture.ManagedLearning.reply

    def event(self, title, **kw):
        n = self.save(title, "开发已完成。", **kw)
        with self.store.db() as db:
            return memory_events.lookup(db, self.who, n["id"], n["revision"])

    def allowed(self, db, *events, provider="flash"):
        return policy.cloud_allowed(db, self.who, self.queue, provider, events)

    def configure(self, db, op):
        view = dict(groups=[dict(topic="青枫", active=1)])
        cmd = project_discovery.Action(op=op, topic="青枫", provider="flash")
        project_briefs.configure(db, self.who, view, cmd, PROVIDERS)

    def test_before_index_same_provider_and_explicit_off(self):
        self.mode("managed")
        plain = self.event("独立记录")
        formal = self.event("模块进度", record=dict(topic="青枫", branch="main"))
        named = self.event("青枫项目的开发")
        with self.store.db(True) as db:
            self.assertFalse(db.execute("SELECT 1 FROM discovery_index").fetchone())
            self.assertTrue(self.allowed(db, plain, formal, named))
            for op in ("brief_on", "brief_off"):
                self.configure(db, op)
                for provider in ("flash", "astra"):
                    self.assertTrue(self.allowed(db, plain, provider=provider))
                    for event in (formal, named):
                        self.assertFalse(self.allowed(db, event, provider=provider))
                        self.assertFalse(self.allowed(db, plain, event, provider=provider))
            self.assertFalse(self.allowed(db, dict(formal, topic="其他")))
        self.call.assert_not_called()

    def test_indexed_accept_alias_rejection_and_member_removal(self):
        self.mode("managed")
        event = self.event("工作流进度")
        with self.store.db(True) as db:
            db.execute("INSERT INTO discovery_index VALUES(?,?,?,?,?,?,?,?)",
                       (*self.who, event["note"], 1, "青枫", 3, "", "accept"))
            self.assertTrue(self.allowed(db, event))
            self.configure(db, "brief_on")
            self.assertFalse(self.allowed(db, event))
            db.execute("UPDATE discovery_index SET topic='别名',decision='accept:synthetic'")
            self.assertFalse(self.allowed(db, event))
            self.configure(db, "brief_off")
            self.assertFalse(self.allowed(db, event))
            db.execute("UPDATE discovery_index SET decision='reject'")
            self.assertFalse(self.allowed(db, event))
            db.execute("DELETE FROM members WHERE project=? AND user=?", self.who)
            self.assertFalse(self.allowed(db, event))
            self.assertIsNone(project_briefs.record(db, self.who, "青枫"))
        self.call.assert_not_called()

    def test_single_project_never_grants_global_access(self):
        self.mode("managed")
        other = self.event("不同来源", actor=self.key("a", "Other"))
        ordinary = self.event("普通内容")
        with self.store.db(True) as db:
            self.configure(db, "brief_on")
            self.assertFalse(self.allowed(db, other))
            self.assertFalse(self.allowed(db, ordinary, other))
            self.assertFalse(self.allowed(db, dict(ordinary, generation=0)))
            db.execute("DELETE FROM members WHERE project=? AND user=?", self.who)
            self.assertFalse(self.allowed(db, ordinary))
            self.assertIsNone(project_briefs.record(db, self.who, "青枫"))
        self.call.assert_not_called()


class HistoricalScope(TestCase):
    who = existing.ExistingScope.who
    setUp = existing.ExistingScope.setUp
    cmd = existing.ExistingScope.cmd
    switch = existing.ExistingScope.switch
    receipt = existing.ExistingScope.receipt

    def test_existing_receipt_cannot_override_project_off(self):
        import managed_learning

        uid = self.receipt()
        self.switch(mode="managed", providers=["flash"], sources=[], existing=True)
        self.assertTrue(managed_learning.batch(self.queue, False))
        with self.store.db(True) as db:
            event = memory_events.lookup(db, self.who, uid, 1)
            self.assertTrue(policy.cloud_allowed(db, self.who, self.queue, "flash", [event]))
            db.execute("INSERT INTO discovery_index VALUES(?,?,?,?,?,?,?,?)",
                       (*self.who, uid, 1, "青枫", 3, "", "accept"))
            project_briefs.configure(db, self.who, {}, project_discovery.Action(
                op="brief_off", topic="青枫"), PROVIDERS)
            self.assertFalse(policy.cloud_allowed(db, self.who, self.queue, "flash", [event]))
        managed_learning.batch(self.queue, True)
        self.call.assert_not_called()
