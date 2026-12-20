"""Synthetic SQLite history, local Studio and the in-process HTTPS gateway."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import dossier
import test_web_portal
from memory import Store, digest
from recall import app_for
from snapshots import backup, restore
from test_store import Stub

URL = "/v1/studio/timeline"
T0 = "2026-01-01T00:00:00.000+00:00"
T1 = "2026-01-01T00:00:00.001+00:00"
T2 = "2026-01-01T00:00:00.002+00:00"
QUERY = dict(topic="青枫", branch="", as_of=T1)
META = dict(topic="青枫", stage="tested", evidence="run 1", certainty="confirmed")


class TimelineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root / "db", Stub())
        self.key = self.store.issue("alice", "one", "Studio", "studio", True)
        self.actor = self.store.auth(self.key)

    def save(self, at, old=None, **changes):
        data = dict(title="测试", body="结果", record=META)
        if old:
            data.update(id=old["id"], revision=old["revision"])
        with patch("memory.stamp", return_value=at):
            return self.store.save(self.actor, dict(data, **changes))

    def read(self, **changes):
        return dossier.timeline(self.store, self.actor, dossier.TimelineQuery(**dict(QUERY, **changes)))

    def test_exact_revision_and_precision(self):
        first = self.save(T1, session="synthetic", event_id="run")
        second = self.save(T1, first, title="第二版", body="改稿", record=dict(topic="青枫"))
        self.save(T2, second)
        self.assertFalse(self.read(as_of=T0)["items"])
        result = self.read(as_of="2026-01-01T08:00:00.001999+08:00")
        self.assertEqual(result["as_of"], "2026-01-01T00:00:00.001999+00:00")
        self.assertEqual(result["version"], 1)
        self.assertEqual(result["items"], [dict(second, record=dossier.Record(topic="青枫").model_dump())])
        self.assertEqual(second["origin"], digest("synthetic")[:16])
        self.assertNotIn("idem", result["items"][0])
        self.assertEqual(self.read(as_of=T2)["items"], dossier.current(self.store, self.actor)["items"])

    def test_legacy_fields_and_scope(self):
        first = self.save(T0)
        self.save(T2, first)
        with self.store.db(True) as db:
            raw = db.execute("SELECT record FROM revisions WHERE revision=1").fetchone()[0]
            historical = dict(json.loads(raw), origin="stale", source_path="synthetic")
            db.execute("UPDATE revisions SET record=? WHERE revision=1", (json.dumps(historical),))
        item = self.read(as_of="2026-01-01T00:00Z")["items"][0]
        self.assertEqual(item["origin"], "")
        self.assertNotIn("source_path", item)
        for field in ("owner", "project", "scope"):
            with self.store.db(True) as db:
                changed = dict(historical, **{field: "other"})
                db.execute("UPDATE revisions SET record=? WHERE revision=1", (json.dumps(changed),))
            self.assertFalse(self.read()["items"])

    def test_no_fallback_and_current_revocation(self):
        for changes in (
            dict(status="draft"), dict(status="archived"), dict(record=None),
            dict(record=None, scope="shared"), dict(record=dict(topic="青枫", branch="dev")),
            dict(record=dict(topic="其他")),
        ):
            with self.subTest(changes=changes):
                first = self.save(T0)
                middle = self.save(T1, first, **changes)
                self.assertNotIn(first["id"], [i["id"] for i in self.read(as_of=T0)["items"]])
                self.save(T2, middle)
                self.assertFalse(self.read()["items"])
                self.assertIn(first["id"], [i["id"] for i in self.read(as_of=T0)["items"]])

    def test_order_and_links(self):
        target = self.save(T0)
        gone = self.save(T0)
        other = self.save(T0, record=dict(topic="青枫", branch="Dev"))
        linked = self.save(T1, related=[target["id"], gone["id"], other["id"]])
        peer = self.save(T1)
        self.save(T2, gone, status="archived")
        rows = self.read()["items"]
        self.assertEqual([r["id"] for r in rows],
                         sorted([linked["id"], peer["id"]], reverse=True) + [target["id"]])
        self.assertEqual(next(r for r in rows if r["id"] == linked["id"])["related"], [target["id"]])
        self.assertFalse(self.read(branch="dev")["items"])
        self.assertEqual(self.read(branch="Dev")["items"][0]["id"], other["id"])

    def test_local(self):
        self.save(T1)
        with TestClient(app_for(self.store, 0)) as client:
            self.assertEqual(client.post(URL, json=QUERY).status_code, 401)
            for user, space, access, private in (
                ("bob", "one", "studio", True), ("alice", "two", "studio", True),
                ("alice", "one", "studio", False), ("alice", "one", "write", True),
                ("alice", "one", "read", True),
            ):
                key = self.store.issue(user, space, "Other", access, private)
                client.headers["Authorization"] = "Bearer " + key
                response = client.post(URL, json=QUERY)
                if access == "studio":
                    self.assertEqual(response.json()["items"], [])
                else:
                    self.assertEqual(response.status_code, 403)
            client.headers["Authorization"] = "Bearer " + self.key
            self.assertEqual(client.post(URL, json=QUERY).json(), self.read())
            for key in QUERY:
                data = QUERY.copy()
                del data[key]
                self.assertEqual(client.post(URL, json=data).status_code, 422)
            for bad in ("2026-01-01", "2026-01-01T00:00:00", T1.replace("+00:00", "+01:60"),
                        "0001-01-01T00:00:00+08:00", "2026-02-29T01:00:00Z", 123, None):
                self.assertIn(client.post(URL, json=dict(QUERY, as_of=bad)).status_code, (400, 422))
            for bad in (dict(owner="bob"), dict(topic=" "), dict(branch=None), dict(branch=" ")):
                self.assertIn(client.post(URL, json=dict(QUERY, **bad)).status_code, (400, 422))

    def test_old_database_and_snapshot(self):
        legacy = self.save(T0, record=None)
        with self.store.db(True) as db:
            db.execute("DROP TABLE project_records")
        self.store = Store(self.root / "db", Stub())
        first = self.save(T1, legacy)
        self.save(T2, first, body="新结果")
        self.assertFalse(self.read(as_of=T0)["items"])
        before = self.read()
        self.assertEqual(before["items"][0]["revision"], 2)
        backup(self.store, self.root / "copy")
        restore(self.root / "copy", self.root / "restored", Stub())
        self.store = Store(self.root / "restored", Stub())
        self.actor = self.store.auth(self.store.issue("alice", "one", "Studio", "studio", True))
        self.assertEqual(self.read(), before)


class WebTimelineTests(unittest.TestCase):
    def test_web_session(self):
        web = test_web_portal.WebTests()
        self.addCleanup(web.doCleanups)
        web.setUp()
        self.assertEqual(web.post("timeline", QUERY).status_code, 401)
        web.login()
        note = web.post("memories", dict(title="测试", body="原文", record=META)).json()
        query = dict(QUERY, as_of=note["updated"])
        result = web.post("timeline", query)
        self.assertEqual(result.json()["items"][0]["body"], "原文")
        self.assertEqual(result.headers["cache-control"], "no-store")
        web.headers.pop("X-Recall-Session")
        self.assertEqual(web.post("timeline", query).status_code, 401)
        self.assertNotEqual(web.http.post(URL, json=query, headers={"X-API-Key": web.api}).status_code, 200)
