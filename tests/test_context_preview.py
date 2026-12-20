"""Reference-only automatic context history. Synthetic local identities and data."""

import json
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from assist import Assistant
import context_preview
from memory import Store, new_id
from recall import app_for
from test_agent_lookup import Encoder


QUERY = "长桥档案 样片编号"


class Preview(unittest.TestCase):
    access = "read"

    def setUp(self):
        self.enterContext(patch.object(Assistant, "config", return_value=None))
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()), Encoder())
        self.store.encoder.name = "fixture"
        self.studio = self.grant()
        self.owner = self.store.auth(self.studio)
        self.reader = self.grant(self.access, network=True)
        self.identity = self.store.auth(self.reader)
        self.http = self.enterContext(TestClient(app_for(self.store, 19741, agent_providers={})))

    def grant(self, access="studio", user="Ivy", project="Fields", private=True, network=False):
        return self.store.issue(user, project, "SameLabel", access, private, network=network)

    def save(self, title="长桥档案", body="长桥档案的样片编号为 LH-361。", actor=None, **opts):
        return self.store.save(actor or self.owner, dict(title=title, body=body, **opts))

    def context(self, query=QUERY, token=None, limit=4):
        response = self.http.post("/v1/context", headers={"Authorization": "Bearer " + (token or self.reader)},
                                  json=dict(query=query, limit=limit))
        self.assertEqual(response.status_code, 200)
        call = self.store.state(self.owner)["calls"][0]
        return call, response.json()["items"]

    def get(self, call, token=None, code=200):
        response = self.http.get("/v1/studio/context-preview/" + call["id"],
                                 headers={"Authorization": "Bearer " + (token or self.studio)})
        self.assertEqual(response.status_code, code)
        self.assertIn("no-store", response.headers["cache-control"])
        return response.json()

    def sql(self, statement, args=()):
        with self.store.db(True) as db:
            db.execute(statement, args)

    def test_exact_excerpt_order_unicode_and_no_raw_history(self):
        body = "不应展示开头。" + "松枝" * 340 + "长桥档案的样片编号为 LH-361。" + "云霞" * 380 + "不应展示末尾。"
        self.save(body=body)
        self.save(title="长桥档案补录", body="…长桥档案样片编号为 LH-781。…")
        call, original = self.context(limit=3)
        self.assertEqual(len(original), 2)
        self.assertEqual(call["preview"], "recorded")
        self.assertEqual(call["query"], call["id"][:10])
        self.assertNotIn(self.identity["id"], str(call))
        self.assertTrue(all(isinstance(n, int) for n in call["trace"].values()))
        with self.store.db() as db:
            audit = repr([tuple(r) for r in db.execute("SELECT * FROM calls")])
            metadata, = db.execute("SELECT statistics FROM retrieval_traces").fetchone()
            meta = json.loads(metadata)["preview"]
            self.assertEqual(meta["grant"], dict(id=self.identity["id"], access=self.access,
                                                 private=1, network=1, auto=0, expires=0))
            self.assertEqual(set(meta), {"grant", "budget", "policy", "parts"})
            for sensitive in (self.reader, self.identity["hash"], QUERY, "长桥", "LH-361", "云霞", "LH-781"):
                self.assertNotIn(sensitive, audit + metadata)
                self.assertNotIn(sensitive, json.dumps(json.loads(metadata), ensure_ascii=False))
        with patch.object(self.store.encoder, "encode", side_effect=AssertionError("unexpected search")):
            reply = self.get(call)
        self.assertEqual((reply["status"], reply["limit"], reply["budget"], reply["returned"]),
                         ("complete", 3, 500, 2))
        self.assertEqual(reply["policy"], "automatic-v2")
        self.assertEqual(reply["client_access"], self.access)
        self.assertEqual(reply["client_suffix"], self.identity["id"][-6:])
        self.assertNotIn("不应展示", str(reply))
        for i, (expected, item) in enumerate(zip(original, reply["items"], strict=True)):
            self.assertEqual({"content", "title", "position", "revision", "source"}, set(item))
            self.assertEqual(item["position"], i + 1)
            for key in ("content", "title", "source", "revision"):
                self.assertEqual(expected[key], item[key])
        self.assertEqual(len(self.store.state(self.owner)["calls"]), 1)
        self.sql("DELETE FROM calls WHERE id=?", (call["id"],))
        self.get(call, code=404)
        with self.store.db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM retrieval_traces").fetchone())

    def test_no_context_metadata_for_manual_search_studio_or_legacy(self):
        self.save()
        self.store.search(self.identity, QUERY)
        manual = self.store.state(self.owner)["calls"][0]
        studio, _ = self.context(token=self.studio)
        empty = self.store.issue("Ivy", "Fields", "Other", "read", False)
        first, items = self.context(token=empty)
        self.assertEqual(items, [])
        self.assertEqual(self.get(first)["status"], "empty")
        self.sql("INSERT INTO calls VALUES(?,?,?,?,?,?,?)",
                 (new_id(), "Fields", "Ivy", "SameLabel", "2099-10-12", "digest", "[]"))
        old = self.store.state(self.owner)["calls"][0]
        for call in manual, studio, old:
            self.assertNotIn("preview", call)
            self.assertEqual(self.get(call), {"status": "unrecorded", "items": []})

    def test_only_current_private_studio_and_no_cross_project_or_owner(self):
        self.save()
        call, _ = self.context()
        for actor in self.grant(user="Will"), self.grant(project="Branch"):
            self.get(call, actor, 404)
        for actor in self.grant(private=False), self.reader, self.grant("write"):
            self.get(call, actor, 403)
        self.sql("DELETE FROM clients WHERE id=?", (self.owner["id"],))
        with self.assertRaises(PermissionError):
            context_preview.preview(self.store, self.owner, call["id"])

    def test_project_switch_replaces_session_and_rechecks_original_membership(self):
        self.save()
        call, _ = self.context()

        def change(key, project, create=False):
            response = self.http.post("/v1/studio/switch", headers={"Authorization": "Bearer " + key},
                                      json=dict(project=project, create=create))
            self.assertEqual(response.status_code, 200)
            return response.json()["token"]

        switched = change(self.studio, "Second", True)
        self.get(call, switched, 404)
        self.get(call, self.studio, 403)
        current = change(switched, "Fields")
        self.assertEqual(self.get(call, current)["status"], "complete")
        self.get(call, switched, 403)

    def test_revocation_during_embedding_does_not_issue_a_context_or_receipt(self):
        self.save()
        original = self.store.encoder.encode

        def revoke(query):
            self.sql("DELETE FROM clients WHERE id=?", (self.identity["id"],))
            return original(query)

        with patch.object(self.store.encoder, "encode", side_effect=revoke):
            with self.assertRaises(PermissionError):
                self.store.context(self.identity, QUERY)
        self.assertFalse(self.store.state(self.owner)["calls"])

    def test_original_credential_id_scope_expiry_grant_and_membership(self):
        note = self.save()
        call, _ = self.context()
        uid = (self.identity["id"],)
        changed = "write" if self.access == "read" else "read"
        for change, undo in (
            ("UPDATE clients SET private=0 WHERE id=?", "UPDATE clients SET private=1 WHERE id=?"),
            ("UPDATE clients SET expires=1 WHERE id=?", "UPDATE clients SET expires=0 WHERE id=?"),
            ("UPDATE clients SET expires=4000000000 WHERE id=?", "UPDATE clients SET expires=0 WHERE id=?"),
            ("UPDATE clients SET auto=1 WHERE id=?", "UPDATE clients SET auto=0 WHERE id=?"),
            (f"UPDATE clients SET access='{changed}' WHERE id=?",
             f"UPDATE clients SET access='{self.access}' WHERE id=?"),
            ("UPDATE clients SET access='studio' WHERE id=?",
             f"UPDATE clients SET access='{self.access}' WHERE id=?"),
            ("DELETE FROM network_grants WHERE client_id=?", "INSERT INTO network_grants VALUES(?)"),
        ):
            self.sql(change, uid)
            self.assertEqual(self.get(call), {"status": "unavailable", "items": []})
            self.assertNotIn(note["id"], str(self.store.state(self.owner)["calls"]))
            self.sql(undo, uid)
            self.assertEqual(self.get(call)["status"], "complete")
        self.sql("DELETE FROM clients WHERE id=?", uid)
        self.grant(self.access, network=True)
        self.assertEqual(self.get(call), {"status": "unavailable", "items": []})
        self.sql("DELETE FROM members WHERE project='Fields' AND user='Ivy'")
        self.get(call, code=403)

    def test_hidden_revised_and_archived_cannot_reappear(self):
        first = self.save()
        second = self.save("长桥档案补充", "长桥档案样片编号为 LH-703。")
        call, original = self.context()
        self.assertEqual(len(original), 2)

        def only_second():
            reply = self.get(call)
            self.assertEqual(reply["status"], "partial")
            self.assertNotIn(first["id"], str(reply))
            self.assertNotIn("LH-361", str(reply))
            self.assertEqual([item["content"] for item in reply["items"]], [second["body"]])
            self.assertNotIn(first["id"], str(self.store.state(self.owner)["calls"]))

        self.sql("INSERT INTO agent_private VALUES('Fields','Ivy',?)", (first["id"],))
        only_second()
        self.sql("DELETE FROM agent_private WHERE note=?", (first["id"],))
        with patch("evolution.hints", return_value={first["id"]: 0.}):
            only_second()
        self.save(body="新修订不应出现在旧记录。", id=first["id"], revision=1)
        only_second()
        self.save(second["title"], second["body"], id=second["id"], revision=1, status="archived")
        self.assertFalse(self.get(call)["items"])

    def test_shared_only_and_visibility_revocation(self):
        foreign = self.store.auth(self.grant(user="Will"))
        self.save(title="别人的长桥档案", actor=foreign)
        reader = self.grant("read", private=False)
        self.save("长桥档案自用", "长桥档案样片编号为 LH-592。")
        public = self.save(actor=foreign, scope="shared")
        call, original = self.context(token=reader)
        self.assertEqual([item["id"] for item in original], [public["id"]])
        self.assertEqual(self.get(call)["items"][0]["content"], public["body"])
        self.save(actor=foreign, id=public["id"], revision=1, scope="private")
        self.assertFalse(self.get(call)["items"])

    def test_public_withdrawal_private_foreign_change_and_hard_deletion(self):
        foreign = self.store.auth(self.grant(user="Will"))
        published = self.save(actor=foreign, scope="shared")
        self.save("另一成员长桥档案", "长桥档案样片编号为 LH-777。", actor=foreign)
        call, original = self.context()
        self.assertEqual([item["id"] for item in original], [published["id"]])
        reply = self.get(call)
        self.assertEqual(reply["client_access"], self.access)
        self.assertEqual([item["content"] for item in reply["items"]], [published["body"]])
        self.save(actor=foreign, id=published["id"], revision=1, scope="private")
        self.assertFalse(self.get(call)["items"])
        self.assertNotIn(published["id"], str(self.store.state(self.owner)["calls"]))
        note = self.save()
        call, original = self.context()
        self.assertEqual(len(original), 1)
        self.sql("DELETE FROM notes WHERE id=?", (note["id"],))
        self.assertFalse(self.get(call)["items"])
        self.assertNotIn(note["id"], str(self.store.state(self.owner)["calls"]))

    def test_new_conflicting_authority_before_lifecycle_scan(self):
        self.save("古塔维护", "古塔负责人为小王。")
        call, original = self.context("古塔负责人")
        self.assertEqual(len(original), 1)
        self.save("古塔交接", "古塔负责人为小林。")
        self.assertFalse(self.get(call)["items"])

    def test_same_stage_conflicting_title_and_separate_branches(self):
        self.save(record=dict(topic="长桥", branch="a"))
        call, items = self.context()
        self.assertEqual(len(items), 1)
        self.save(body="该分支暂时未填写。", record=dict(topic="长桥", branch="b"))
        self.assertEqual(self.get(call)["status"], "complete")
        self.save(body="样片编号为 LH-992。", record=dict(topic="长桥", branch="a"))
        self.assertFalse(self.get(call)["items"])

    def test_modified_slice_or_same_revision_content_never_supplies_new_material(self):
        note = self.save(body="长桥档案样片编号为 LH-361。" + "松果" * 480 + "额外内容。")
        call, _ = self.context()
        with self.store.db() as db:
            raw, = db.execute("SELECT statistics FROM retrieval_traces").fetchone()
        trace = json.loads(raw)
        trace["preview"]["parts"][0][0] = 13
        self.sql("UPDATE retrieval_traces SET statistics=?", (json.dumps(trace),))
        self.assertFalse(self.get(call)["items"])
        self.sql("UPDATE retrieval_traces SET statistics=?", (raw,))
        self.sql("UPDATE notes SET body=? WHERE id=?", ("另一段不同的资料。" * 150, note["id"]))
        self.assertFalse(self.get(call)["items"])

class WritePreview(Preview):
    access = "write"

    def test_local_automatic_sharing_writer_uses_only_read_scope(self):
        self.save()
        writer = self.store.issue("Ivy", "Fields", "Hermes", "write", True, auto=True)
        call, original = self.context(token=writer)
        self.assertEqual(len(original), 1)
        reply = self.get(call)
        self.assertEqual(reply["client_access"], "write")
        self.assertEqual(reply["items"][0]["content"], original[0]["content"])
        self.get(call, writer, 403)
        uid = self.store.auth(writer)["id"]
        self.sql("UPDATE clients SET auto=0 WHERE id=?", (uid,))
        self.assertEqual(self.get(call), {"status": "unavailable", "items": []})

    def test_legacy_receipt_always_requires_read_even_after_role_change(self):
        note = self.save()
        reader = self.grant("read", network=True)
        uid = self.store.auth(reader)["id"]
        call, original = self.context(token=reader)
        grant = [uid, 1, 1]
        text = original[0]["content"]
        # Produce the exact v1 tuple and character range from the old format.
        signature = context_preview._signature(call["id"], 0, grant, note, text)
        trace = dict(call["trace"], preview=dict(policy="automatic-v1", grant=grant, budget=500,
                                                 parts=[[0, len(text), signature]]))
        self.sql("UPDATE retrieval_traces SET statistics=? WHERE call_id=?", (json.dumps(trace), call["id"]))
        reply = self.get(call)
        self.assertEqual(reply["policy"], "automatic-v1")
        self.assertEqual(reply["client_access"], "read")
        self.assertEqual(reply["items"][0]["content"], text)
        self.sql("UPDATE clients SET access='write' WHERE id=?", (uid,))
        self.assertEqual(self.get(call), {"status": "unavailable", "items": []})
        self.assertNotIn(note["id"], str(self.store.state(self.owner)["calls"]))
