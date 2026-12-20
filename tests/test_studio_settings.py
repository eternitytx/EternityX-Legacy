"""Recall U1. Exercised on isolated SQLite stores and synthetic sources only."""
import os
from unittest import TestCase
from unittest.mock import patch
from fastapi.testclient import TestClient

import agent_queue
import astra_daily
import automation_api as api
import automation_policy as policy
import learn_api
import learn_store
import learn_worker
import managed_learning
import managed_archive
import test_automation_control as fixture
import test_daily_full as previous
import test_learning_store as samples
from test_agent_pipeline import PROVIDERS, USAGE
from test_astra_daily import at
from recall import app_for


class Settings:
    def read(self):
        return api.manage(self.queue,self.admin,api.Overview(op="overview"))

    def settings(self, request, op, **kw):
        view = self.read()
        return api.manage(self.queue,self.admin,request(op=op,generation=view["generation"],
                          settings_version=view["settings_version"],consent=True,**kw))

    def hold(self, paused, *, daily=False):
        return self.settings(api.Suspend,"daily_pause" if daily else "suspend",paused=paused)


class SavedAccess(Settings,TestCase):
    for name in ("setUp","who","proof","mode","save","key","configure","info","seed","enable","reply","tick"):
        locals()[name] = getattr(previous.DailyReading,name)

    def test_open_learning_editor_cannot_change_scope_across_suspension(self):
        self.seed()
        def editor():
            with self.store.db() as db:
                version = learn_store.settings(db, self.who)["version"]
            return learn_api.Settings(op="settings",version=version,enabled=True,policy="review",
                                      model="rules",threshold=.94)
        original = editor()
        self.hold(True)
        held = editor()
        for request in (original, held):
            with self.assertRaises(learn_store.Stale):
                learn_api.manage(self.queue, self.admin, request)
        self.hold(False)
        with self.assertRaises(learn_store.Stale):
            learn_api.manage(self.queue, self.admin, held)

    def test_daily_authorization_is_independent_until_astra_revocation(self):
        self.seed()
        self.enable()
        def preview(providers):
            scope = dict(mode="managed",providers=providers,sources=[self.writer["id"]])
            receipt = api.manage(self.queue,self.admin,api.Preview(op="preview",**scope))
            return api.Apply(op="apply",**scope,consent=True,fingerprint=receipt["fingerprint"])
        stale = preview(["astra"])
        self.hold(True)
        self.hold(False)
        with self.assertRaises(learn_store.Stale):
            api.manage(self.queue,self.admin,stale)
        self.hold(True,daily=True)
        api.manage(self.queue,self.admin,preview(["astra"]))
        daily = self.read()["daily"]
        self.assertTrue(daily["paused"] and daily["full_read"] and not daily["active"])
        self.hold(False,daily=True)
        self.assertTrue(self.read()["daily"]["full_read"])
        api.manage(self.queue,self.admin,preview(["flash"]))
        self.assertFalse(self.read()["daily"]["enabled"])
        api.manage(self.queue,self.admin,preview(["astra"]))
        self.assertFalse(self.read()["daily"]["enabled"])
        self.configure()
        self.assertFalse(self.read()["daily"]["full_read"])

    def test_daily_and_global_suspension_are_independent(self):
        self.seed(self.admin)
        self.enable()
        self.tick()
        self.hold(True,daily=True)
        self.assertFalse(managed_learning.batch(self.queue, True))
        self.assertEqual(self.read()["mode"],"managed")
        self.assertTrue(self.read()["daily"]["full_read"])
        self.hold(True)
        self.queue = agent_queue.Queue(self.store,None,providers=PROVIDERS)
        view = self.read()
        self.assertEqual((view["mode"],view["suspended"],view["resume_mode"]),("paused",True,"managed"))
        self.assertTrue(view["daily"]["paused"])
        self.assertFalse(view["daily"]["active"])
        self.assertTrue(view["daily"]["full_read"])
        self.assertFalse(view["connections"][0]["effective"])
        self.assertFalse(managed_learning.batch(self.queue,True))
        self.hold(False)
        self.assertFalse(managed_learning.batch(self.queue,True))
        self.hold(False,daily=True)
        self.assertTrue(managed_learning.batch(self.queue,True))
        page = lambda: api.manage(self.queue,self.admin,api.Suggestions(op="suggestions"))
        card, = page()["items"]
        self.hold(True)
        self.assertEqual(page()["items"][0]["job"],card["job"])
        with self.store.db() as db:
            self.assertFalse(policy.allows(db,self.who,"global_cloud",provider="astra"))
        self.hold(False)
        self.assertEqual(self.read()["generation"],1)
        self.assertEqual(page()["items"][0]["job"],card["job"])
        with self.store.db(True) as db:
            db.execute("PRAGMA recursive_triggers=ON")
            astra_daily.configure(db,self.who,self.queue,enabled=True,hour=4,now=at(6))
        self.assertTrue(self.info()["full_read"])
        self.tick(at(8))
        self.assertFalse(managed_learning.batch(self.queue,True))
        self.assertEqual(self.call.call_count,1)
        self.settings(api.Daily,"astra_daily",enabled=False,hour=4)
        self.assertFalse(self.info()["full_read"])
        self.assertEqual(page()["total"],0)

    def test_even_immediate_resume_discards_inflight_and_retains_bill(self):
        self.seed(self.admin)
        self.enable()
        self.tick()
        def late(*args):
            self.hold(True)
            self.hold(False)
            return self.reply(*args)
        self.call.side_effect = late
        self.assertTrue(managed_learning.batch(self.queue,True))
        run = self.info()["recent"][0]
        self.assertEqual((run["calls"],run["tokens"],run["full"]["delivered"]),(1,USAGE["total_tokens"],0))
        self.assertEqual(run["states"],{"stale":1})
        self.assertFalse(managed_learning.batch(self.queue,True))

    def test_revoking_model_during_hold_cannot_reauthorize_it(self):
        self.seed()
        self.enable()
        self.hold(True)
        def change(providers):
            scope = dict(mode="managed",providers=providers,sources=[self.writer["id"]])
            check = api.manage(self.queue,self.admin,api.Preview(op="preview",**scope))
            self.assertEqual(check["current"],"paused")
            return api.manage(self.queue,self.admin,api.Apply(op="apply",**scope,
                              fingerprint=check["fingerprint"],consent=True))
        self.assertTrue(change(["astra"])["suspended"])
        self.assertTrue(self.read()["daily"]["full_read"])
        with self.assertRaises(learn_store.Stale):
            change(["astra","flash"])
        self.hold(False)
        self.assertTrue(self.read()["daily"]["active"])
        self.hold(True)
        scope = dict(mode="managed",providers=[],sources=[])
        check = api.manage(self.queue,self.admin,api.Preview(op="preview",**scope))
        api.manage(self.queue,self.admin,api.Apply(op="apply",**scope,
                   fingerprint=check["fingerprint"],consent=True))
        self.hold(False)
        self.assertFalse(self.read()["daily"]["enabled"])
        self.assertFalse(self.read()["daily"]["full_read"])
        self.assertFalse(any(p["authorized"] for p in self.read()["providers"]))


class CaptureAndArchive(Settings,TestCase):
    for name in ("setUp","who","payload","switch","cmd","endpoint"):
        locals()[name] = getattr(fixture.SpaceControl,name)

    def test_paired_intake_keeps_grants_and_rejects_held_turns(self):
        self.switch("managed",["astra"])
        send = lambda x: learn_store.enqueue(self.queue,self.codex,x,self.proof)["status"]
        self.assertEqual(send(self.payload(samples.ACTIVE)),"queued")
        binding = self.read()["connections"][0]
        self.hold(True)
        self.assertFalse(learn_worker.batch(self.queue,False))
        held = self.payload(samples.ACTIVE)
        self.assertEqual(send(held),"disabled")
        self.hold(False)
        self.assertTrue(learn_worker.batch(self.queue,False))
        self.assertEqual(send(held),"ignored")
        info = learn_store.status(self.store,self.codex,self.proof)
        self.assertTrue(info["enabled"])
        self.assertEqual(send(self.payload(samples.ACTIVE,epoch=info["epoch"])),"queued")
        actual = self.read()["connections"][0]
        self.assertTrue(binding["authorized"] and actual["authorized"] and actual["effective"])
        self.hold(True)
        with self.store.db(True) as db:
            db.execute("UPDATE learn_clients SET enabled=0 WHERE client=?",(self.codex["id"],))
        self.hold(False)
        self.assertFalse(learn_store.status(self.store,self.codex,self.proof)["enabled"])
        self.assertFalse(self.read()["connections"][0]["authorized"])
        self.call.assert_not_called()

    def test_suspend_preserves_held_files_and_rules_and_respects_revocation(self):
        self.switch("local")
        self.store.issue("a","field","Studio","studio",True)
        self.enterContext(patch.dict(os.environ,HOME=str(self.root.resolve()), RECALL_PROFILE=str(self.root.resolve()),RECALL_FILE_GUARD=""))
        archive = self.queue.archive = managed_archive.ManagedArchive(self.store,self.root.resolve()/"Recall"/"archives")
        with self.store.db(True) as db:
            db.execute("INSERT INTO filing_rules VALUES(?,?,?,?,?,?,?)",("a"*32,*self.who,"青枫","field",0,0))
        self.store.save(self.admin,dict(title="画册",body="画册优先按拼音排列。"))
        self.assertEqual(archive.enable(self.admin)["count"],1)
        page, = [p for p in archive.root.glob("*/*.md") if p.name!="index.md"]
        original = page.read_bytes()
        self.hold(True)
        self.store.save(self.admin,dict(title="复印",body="我习惯复印时使用双面。"))
        self.assertTrue(archive.tick()["ok"])
        self.assertEqual(page.read_bytes(),original)
        self.assertEqual(len(list(page.parent.glob("*.md"))),2)
        self.assertTrue(self.read()["archive"]["enabled"])
        self.hold(False)
        self.assertTrue(archive.tick()["ok"])
        self.assertEqual(len(list(page.parent.glob("*.md"))),3)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM filing_rules").fetchone()[0],1)
        self.hold(True)
        self.settings(api.Archive,"archive",enabled=False)
        self.hold(False)
        self.assertFalse(page.exists())
        self.assertFalse(self.read()["archive"]["enabled"])

    def test_authorized_space_and_guarded_http_only(self):
        self.switch("managed",["astra"])
        with TestClient(app_for(self.store,19741,agent_providers=PROVIDERS)) as client:
            def send(token, **data):
                return client.post(self.endpoint,json=data,headers={"Authorization": "Bearer "+token})
            before = send(self.admin_key,op="overview").json()
            command = dict(op="suspend",paused=True,generation=before["generation"],
                           settings_version=before["settings_version"],consent=True)
            self.assertEqual(send(self.writer_key,**command).status_code,403)
            self.assertEqual(send(self.admin_key,**(command|dict(consent=False))).status_code,409)
            self.assertEqual(send(self.admin_key,**command).status_code,200)
            self.assertEqual(send(self.admin_key,**command).status_code,409)
            self.assertEqual(send(self.admin_key,op="overview").json()["mode"],"paused")
            self.assertFalse(api.manage(self.queue,self.other,api.Overview(op="overview"))["suspended"])
