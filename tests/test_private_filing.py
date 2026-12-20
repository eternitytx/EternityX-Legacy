"""Real Store, policy controls, local worker and Studio reads. No outbound requests."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

import automation_api as api
import filing
import learn_store
import project_discovery
import test_managed_learning as fixture
import test_managed_maintenance as samples
from recall import app_for


class PrivateFiling(TestCase):
    who = fixture.ManagedLearning.who
    proof = fixture.ManagedLearning.proof
    for name in ("setUp", "mode", "save", "key", "reply"):
        locals()[name] = getattr(fixture.ManagedLearning, name)

    def view(self, actor=None):
        return api.manage(self.queue, actor or self.admin, api.Overview(op="overview"))

    def confirm(self, command, actor=None, state=None, **kw):
        view = state or self.view(actor)
        cmd = command(generation=view["generation"], settings_version=view["settings_version"],
                      consent=True, **kw)
        return api.manage(self.queue, actor or self.admin, cmd)

    def capture(self, text="我确认青枫项目先在甲机试运行。"):
        item = samples.Maintenance.deliver(self, text)
        self.assertEqual(item["status"], "added")
        return self.store.read(self.admin, item["note"])

    def prepare(self):
        self.mode("local")
        self.target = self.store.auth(self.store.issue("a", "field", "Studio", "studio", True))
        self.peer = self.store.auth(self.store.issue("b", "field", "Studio", "studio", True))
        self.store.issue("b", "elsewhere", "Other", "studio", True)
        with self.store.db(True) as db:
            db.execute("INSERT INTO discovery_spaces VALUES(?,?)", self.who)
        self.seed = self.save("青枫项目的开发", "导出已实现。")
        self.assertEqual(project_discovery.tick(self.store), 1)
        options = self.view()["filing"]
        self.assertEqual(options["targets"], ["field"])
        self.assertEqual(options["topics"], ["青枫"])
        self.rule = dict(op="file_rule", topic="青枫", target="field")
        self.confirm(api.FileRule, **self.rule)

    def test_current_only_non_duplicating_and_private(self):
        self.prepare()
        self.assertFalse(filing.tick(self.store))
        self.assertFalse(self.view(self.target)["filing"]["recent"])
        n = self.capture()
        waiting, = self.view()["filing"]["recent"]
        self.assertEqual(waiting["state"], "private")
        self.assertIn("后台尚未处理", waiting["reason"])
        mixed = self.capture("记住，青枫项目的另一个目标是云松项目的打包。")
        self.save("青枫项目的进展", "已完成回归测试。")  # unsigned API, same key
        self.assertTrue(filing.tick(self.store))
        self.assertFalse(filing.tick(self.store))
        recent, = self.view(self.target)["filing"]["recent"]
        self.assertEqual((recent["note"], recent["revision"], recent["source"], recent["state"]),
                         (n["id"], 1, "lab", "filed"))
        self.assertEqual(recent["excerpt"], "青枫项目的试运行位置为甲机")
        by_id = {r["note"]: r for r in self.view()["filing"]["recent"]}
        self.assertEqual(by_id[mixed["id"]]["state"], "review")
        self.assertFalse(self.view(self.peer)["filing"]["recent"])
        with self.store.db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM notes WHERE project='field'").fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM filing_links").fetchone()[0], 1)
        self.save("青枫项目的测试", "暂缓发布。", self.admin, id=n["id"], revision=1)
        self.assertFalse(self.view(self.target)["filing"]["recent"])
        self.call.assert_not_called()

    def test_no_grant_by_membership_and_no_replay_after_stop(self):
        self.prepare()
        with self.assertRaises(PermissionError):
            self.confirm(api.FileRule, op="file_rule", topic="青枫", target="elsewhere")
        with self.assertRaises(learn_store.Stale):
            self.confirm(api.FileRule, op="file_rule", topic="新项目", target="field")
        with self.assertRaises(learn_store.Stale):
            self.confirm(api.FileRule, **self.rule)
        self.capture()
        self.assertTrue(filing.tick(self.store))
        self.assertTrue(self.view(self.target)["filing"]["recent"])
        uid = self.view()["filing"]["rules"][0]["id"]
        with self.assertRaises(learn_store.Stale):
            self.confirm(api.UnfileRule, self.peer, op="unfile_rule", id=uid)
        self.confirm(api.UnfileRule, op="unfile_rule", id=uid)
        self.assertFalse(self.view(self.target)["filing"]["recent"])
        self.confirm(api.FileRule, **self.rule)
        self.assertFalse(filing.tick(self.store))
        self.assertFalse(self.view(self.target)["filing"]["recent"])
        self.mode("paused")
        self.assertFalse(self.view()["filing"]["rules"])
        self.mode("local")
        self.confirm(api.FileRule, **self.rule)
        requirement = self.capture("我确认青枫项目必须完成回归测试。")
        self.assertTrue(filing.tick(self.store))
        recent, = self.view(self.target)["filing"]["recent"]
        self.assertEqual((recent["topic"], recent["note"], recent["state"]),
                         ("青枫", requirement["id"], "filed"))
        with self.store.db(True) as db:
            db.execute("DELETE FROM members WHERE project='field' AND user='a'")
            self.assertFalse(db.execute("SELECT 1 FROM filing_links").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM filing_rules").fetchone())

    def test_corroborated_project_is_selectable_but_does_not_authorize_itself(self):
        self.mode("local")
        self.store.issue("a", "field", "Studio", "studio", True)
        with self.store.db(True) as db:
            db.execute("INSERT INTO discovery_spaces VALUES(?,?)", self.who)
        for suffix in ("甲", "乙"):
            self.save("绿洲工作台的排班测试" + suffix, "已完成回归" + suffix)
        project_discovery.tick(self.store)
        with self.store.db(True) as db:
            db.execute("UPDATE discovery_index SET strength=2,topic='绿洲工作台'")
        data = self.view()["filing"]
        self.assertEqual(data["topics"], ["绿洲工作台"])
        self.assertFalse(data["rules"])
        self.assertFalse(data["recent"])

    def test_source_revoke_takes_effect_before_another_worker_cycle(self):
        self.prepare()
        self.capture()
        self.assertTrue(filing.tick(self.store))
        self.assertTrue(self.view(self.target)["filing"]["recent"])
        with self.store.db(True) as db:
            db.execute("UPDATE learn_installations SET paused=1 WHERE client=?", (self.writer["id"],))
        self.assertFalse(self.view(self.target)["filing"]["recent"])
        self.assertFalse(self.view()["filing"]["recent"])
        with self.store.db(True) as db:
            db.execute("UPDATE learn_installations SET paused=0 WHERE client=?", (self.writer["id"],))
        self.assertFalse(self.view(self.target)["filing"]["recent"])

    def test_changing_destination_role_requires_a_new_rule(self):
        self.prepare()
        note = self.capture()
        self.assertTrue(filing.tick(self.store))
        self.assertTrue(self.view(self.target)["filing"]["recent"])
        with self.store.db(True) as db:
            db.execute("UPDATE members SET role='member' WHERE project='field' AND user='a'")
            db.execute("UPDATE members SET role='owner' WHERE project='field' AND user='a'")
        self.assertFalse(self.view(self.target)["filing"]["recent"])
        self.assertFalse(self.view()["filing"]["rules"])
        self.assertEqual(self.store.read(self.admin, note["id"])["revision"], 1)

    def test_unprocessed_event_cannot_cross_a_rapid_regrant(self):
        self.prepare()
        old = self.capture()
        # Suspend and reopen before the worker even has a chance to run.
        with self.store.db(True) as db:
            for paused in (1, 0):
                db.execute("UPDATE learn_installations SET paused=? WHERE client=?",
                           (paused, self.writer["id"]))
        self.assertTrue(filing.tick(self.store))
        self.assertFalse(self.view(self.target)["filing"]["recent"])
        self.assertFalse(self.view()["filing"]["recent"])
        self.assertEqual(self.store.read(self.admin, old["id"])["revision"], 1)
        new = self.capture("我确认青枫项目的输出格式为双栏。")
        self.assertTrue(filing.tick(self.store))
        filed, = self.view(self.target)["filing"]["recent"]
        self.assertEqual((filed["note"], filed["state"]), (new["id"], "filed"))

    def test_archive_requires_both_studio_and_current_local_identity(self):
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(home), RECALL_PROFILE=str(home)))
        root = home / "Recall"
        self.store = fixture.Store(root / "data", fixture.Stub())
        self.queue = fixture.agent_queue.Queue(self.store, None, providers={})
        self.admin = self.key("a", "Studio", access="studio")
        self.mode("local")
        self.queue.mount_archive()
        self.assertFalse(self.view()["archive"]["available"])
        config = root / "config" / "studio.json"
        config.parent.mkdir(mode=0o700)
        config.write_text('{"user":"a","project":"lab"}')
        config.chmod(0o600)
        original = self.view()
        self.assertTrue(original["archive"]["available"])
        config.write_text('{"user":"b","project":"lab"}')
        self.assertFalse(self.view()["archive"]["available"])
        with self.assertRaises(api.records.Stale):
            self.confirm(api.Archive, state=original, op="archive", enabled=True)
        with self.assertRaises(PermissionError):
            self.confirm(api.Archive, op="archive", enabled=True)
        self.assertFalse(self.view()["archive"]["enabled"])
        self.assertFalse((root / "archives").exists())

    def test_settings_consent_http_and_archive_stop(self):
        self.mode("local")
        home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(home), RECALL_PROFILE=str(home)))
        self.queue.mount_archive()
        self.assertIsNone(self.queue.archive)
        key = self.store.issue("a", "lab", "Studio", "studio", True)
        writer = self.store.issue("a", "lab", "Client", "write", True)
        http = TestClient(app_for(self.store, 19741, agent_providers={}))
        self.addCleanup(http.close)

        def send(token=key, **data):
            return http.post("/v1/studio/automation", json=data,
                             headers={"Authorization": "Bearer " + token})

        pre = send(op="overview").json()
        self.assertFalse(pre["archive"]["available"])
        request = dict(generation=pre["generation"], settings_version=pre["settings_version"],
                       op="cadence", review_days=3, conflict_days=2, consent=True)
        self.assertEqual(send(writer, **request).status_code, 403)
        self.assertEqual(send(**dict(request, consent=False)).status_code, 409)
        self.assertEqual(send(**dict(request, conflict_days=True)).status_code, 422)
        self.assertEqual(send(**dict(request, conflict_days=4)).status_code, 400)
        self.assertEqual(send(**request).status_code, 200)
        self.assertEqual(send(**request).status_code, 409)
        self.assertEqual(self.view()["cadence"], dict(review_days=3, conflict_days=2))
        with self.assertRaises(learn_store.Stale):
            self.confirm(api.Archive, op="archive", enabled=True)
        import managed_archive

        root = home / "Recall" / "archives"
        self.queue.archive = managed_archive.ManagedArchive(self.store, root)
        self.confirm(api.Archive, op="archive", enabled=True)
        note = self.save("偏好", "使用中文输出周报。", self.admin)
        self.assertNotIn("coverage", self.view()["archive"])
        self.queue.maintain_archive(force=True)
        page, = root.glob("*/" + note["id"] + ".md")
        self.assertIn("使用中文输出周报", page.read_text())
        self.assertEqual(self.view()["archive"]["count"], 1)
        before = self.view()
        self.assertEqual(before["archive"]["coverage"], dict(total=1, scope=0, content=0, conflict=0))
        preview = api.manage(self.queue, self.admin, api.Preview(op="preview", mode="paused"))
        self.assertIn("Markdown", preview["note"])
        api.manage(self.queue, self.admin, api.Apply(op="apply", mode="paused",
                   consent=True, fingerprint=preview["fingerprint"]))
        self.assertFalse(page.exists())
        self.assertFalse(self.view()["archive"]["enabled"])
        self.assertNotIn("coverage", self.view()["archive"])
        with self.assertRaises(learn_store.Stale):
            self.confirm(api.Archive, state=before, op="archive", enabled=True)
        self.call.assert_not_called()
