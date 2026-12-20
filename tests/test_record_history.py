"""Studio evidence history uses synthetic stores and in-process HTTP clients."""

import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import test_web_portal
from memory import Store
from recall import app_for
from snapshots import backup, restore
from test_store import Stub
from web_access import revoke_sessions

URL = "/v1/studio/record-history/"
META = dict(topic="青枫", branch="dev", stage="decided", evidence="会议 A", certainty="confirmed")


class HistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.open_store("db")

    def open_store(self, name):
        self.store = Store(self.root / name, Stub())
        key = self.store.issue("alice", "one", "Studio", "studio", True)
        self.actor = self.store.auth(key)
        self.client = self.enterContext(TestClient(app_for(self.store, 0)))
        self.client.headers["Authorization"] = "Bearer " + key

    def save(self, old=None, **changes):
        data = dict(title="方案", body="原决定", record=META)
        if old:
            data.update(id=old["id"], revision=old["revision"])
        return self.store.save(self.actor, dict(data, **changes))

    def items(self, note):
        response = self.client.get(URL + note["id"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        result = response.json()
        self.assertEqual(set(result), {"version", "items"})
        self.assertEqual(result["version"], 1)
        return result["items"]

    def test_draft_restore_and_archive_do_not_reactivate(self):
        first = self.save(session="demo", event_id="demo")
        draft = self.save(first, status="draft", body="待确认",
                          record=dict(META, evidence="会议 B", certainty="reported"))
        self.assertEqual([r["revision"] for r in self.items(draft)], [2, 1])
        restored = self.save(draft, restore=1)
        archived = self.save(restored, status="archived", body="已替代",
                             record=dict(META, evidence="会议 C"))
        rows = self.items(archived)
        self.assertEqual([r["revision"] for r in rows], [4, 3, 2, 1])
        self.assertEqual([r["status"] for r in rows], ["archived", "draft", "draft", "active"])
        self.assertEqual([r["record"]["evidence"] for r in rows], ["会议 C", "会议 A", "会议 B", "会议 A"])
        self.assertEqual(rows[1]["record"]["certainty"], "reported")
        self.assertEqual(rows[-1], dict(first, record=META))
        self.assertEqual(self.client.get("/v1/dossier").json()["items"], [])
        for note in (first, draft, archived):
            query = dict(topic="青枫", branch="dev", as_of=note["updated"])
            self.assertEqual(self.client.post("/v1/studio/timeline", json=query).json()["items"], [])

    def test_change_scope_and_move_back(self):
        note = self.save()
        for meta in (dict(META, topic="其他"), dict(META, branch=""), dict(META, branch="Dev")):
            note = self.save(note, record=meta)
            self.assertEqual([r["revision"] for r in self.items(note)], [note["revision"]])
        for scope in ("private", "shared"):
            note = self.save(note, record=None, scope=scope)
            self.assertEqual(self.client.get(URL + note["id"]).status_code, 404)
        note = self.save(note)
        self.assertEqual([r["revision"] for r in self.items(note)], [7, 1])

    def test_links_are_authorized_at_read_time(self):
        keep, gone, moved, plain = self.save(), self.save(), self.save(), self.save(record=None)
        source = self.save(related=[n["id"] for n in (keep, gone, moved, plain)])
        self.save(gone, status="archived")
        self.save(moved, record=dict(META, topic="其他"))
        self.assertEqual(self.items(source)[0]["related"], [keep["id"]])
        self.save(keep, status="draft")
        self.assertEqual(self.items(source)[0]["related"], [])

    def test_identity_and_revocation(self):
        url = URL + self.save()["id"]
        with TestClient(app_for(self.store, 0)) as client:
            self.assertEqual(client.get(url).status_code, 401)
            for user, space, access, private, status in (
                ("alice", "one", "read", True, 403), ("alice", "one", "write", True, 403),
                ("alice", "one", "studio", False, 403), ("bob", "one", "studio", True, 404),
                ("alice", "two", "studio", True, 404),
            ):
                key = self.store.issue(user, space, "Other", access, private)
                client.headers["Authorization"] = "Bearer " + key
                response = client.get(url)
                self.assertEqual(response.status_code, status)
                self.assertNotIn("会议 A", response.text)
        self.assertEqual(self.client.get(URL + "0" * 32).status_code, 404)
        self.assertEqual(self.client.post("/v1/studio/logout").status_code, 200)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_legacy_and_restored_database(self):
        note = self.save(record=None)
        with self.store.db(True) as db:
            db.execute("DROP TABLE project_records")
        self.open_store("db")
        self.assertEqual(self.client.get(URL + note["id"]).status_code, 404)
        note = self.save(self.save(note), status="archived")
        before = self.items(note)
        self.assertEqual([r["revision"] for r in before], [3, 2])
        backup(self.store, self.root / "copy")
        restore(self.root / "copy", self.root / "restore", Stub())
        self.open_store("restore")
        self.assertEqual(self.items(note), before)

    def test_untrusted_legacy_fields(self):
        first = self.save()
        current = self.save(first)
        with self.store.db(True) as db:
            raw = db.execute("SELECT record FROM revisions WHERE revision=1").fetchone()[0]
        for change in (dict(owner="bob"), dict(project="two"), dict(scope="shared"),
                       dict(id="0" * 32), dict(revision=9), dict(body="password: demo"),
                       dict(title="recall-key://example")):
            with self.store.db(True) as db:
                altered = dict(json.loads(raw), **change)
                db.execute("UPDATE revisions SET record=? WHERE revision=1", (json.dumps(altered),))
            self.assertEqual(self.items(current), [dict(current, record=META)])
        with self.store.db(True) as db:
            altered = dict(json.loads(raw), actor="raw", token="hidden", origin="stale")
            db.execute("UPDATE revisions SET record=? WHERE revision=1", (json.dumps(altered),))
        self.assertEqual(self.items(current)[1], dict(first, record=META))
        with self.store.db(True) as db:
            data = dict(META, evidence="password: demo")
            db.execute("UPDATE project_records SET payload=? WHERE revision=1", (json.dumps(data),))
        self.assertEqual(len(self.items(current)), 1)


class WebHistoryTests(unittest.TestCase):
    def test_session_only(self):
        web = test_web_portal.WebTests()
        self.addCleanup(web.doCleanups)
        web.setUp()
        note = web.store.save(web.store.auth(web.local),
                              dict(title="草案", body="待处理", status="draft", record=META))
        path = "/studio/record-history/" + note["id"]
        self.assertEqual(web.http.get(path, headers=web.headers).status_code, 401)
        web.login()
        result = web.http.get(path, headers=web.headers)
        self.assertEqual(result.json()["items"], [dict(note, record=META)])
        stale = dict(web.headers, **{"X-Recall-Session": "wrong"})
        self.assertEqual(web.http.get(path, headers=stale).status_code, 401)
        for route in ("/v1" + path, "/v1/record-history/" + note["id"]):
            response = web.http.get(route, headers={"X-API-Key": web.api})
            self.assertIn(response.status_code, (403, 404))
        revoke_sessions(web.vault.root)
        self.assertEqual(web.http.get(path, headers=web.headers).status_code, 401)
