import json
from pathlib import Path
import secrets
import tempfile
import unittest

import library
from memory import Store, digest
from adapters.recall.client import blocked, safe_turn
from ov_sync import MAC, MINI, apply, clean, combine, make_record, summary, verify
from sealed_import import Batch
from snapshots import backup, restore
from test_store import Stub
from vault import Vault

RULES = {
    "namespaces": {"aa": "a", "bb": "b"},
    "spaces": {
        "a": ["alice", "X"],
        "b": ["bob", "Y"],
        "review": ["curator", "待核"],
        "agent": ["archive", "history"],
        "shared": ["manager", "shared"],
    },
    "automatic": ["a", "b"],
    "evidence": {"a": ["Alice"], "b": ["Bob"]},
    "named_folders": {"Alice": "a", "Bob": "b"},
    "resource_owners": {"together": "shared"},
    "shared_members": ["a", "b"],
    "versions": {},
}


class ImportTests(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.root = Path(box.name)
        self.v = Vault(self.root, initialize=True)
        self.batch = Batch(self.v)
        self.store = Store(self.root / "target", Stub())
        # Keep the general deduplication fixture independent of the phone detector.
        self.private = "ab".join(secrets.token_hex(4) for _ in range(3))
        self.rules = {**RULES, "versions": {}}

    def record(self, tail, text, *, who="aa", old=False):
        path = f"user/{who}/memories/" + tail + ".md"
        return make_record(
            path,
            ("text/markdown", text),
            self.rules,
            "1000" if old else "20000000000",
            [MAC if old else MINI],
            self.batch,
        )

    def test_readable_paths_and_document_checksums(self):
        slug = "how-to-install-a-private-memory-service-on-your-computer"
        for value in (
            "https://example.invalid/docs/" + slug + "/index.html?page=2#part",
            "/Users/test/export/long-project-1731234567-abcdef21-2026-12-16/plan.md",
            "/Volumes/drive/monthly_product_reports_2025_2026_20261216_091800.csv",
            "文件 SHA-256 为 `" + "abc123ef" * 8 + "`",
            "文件 SHA-256：`" + "abc123ef" * 8 + "`",
        ):
            flags = set()
            self.assertFalse(blocked(value))
            self.assertEqual(clean(value, flags), value)
            self.assertFalse(flags)
        self.assertFalse(safe_turn("https://example.invalid/" + slug))
        for value in (
            slug, "https://example.invalid/token/" + slug,
            "https://example.invalid/?target=/" + slug,
            "https://example.invalid/" + "abcd1234" * 6,
            "https://example.invalid/?sha256=" + "ab12" * 16,
            "https://example.invalid/" + slug + "-Z8u3GG1p94ZZ",
            "https://example.invalid/sk-" + slug,
            "password=" + slug,
        ):
            self.assertTrue(blocked(value), value)
            self.assertNotEqual(clean(value, set()), value)

    def test_mask_just_the_signed_field(self):
        for key in ("sig", "token", "X-Amz-Signature", "API_KEY", "access_token", "jwt"):
            prefix = "https://example.invalid/docs/plan?lang=zh&" + key + "="
            suffix = "&page=2#section"
            url = prefix + self.private + suffix
            self.assertTrue(blocked(url))
            masked = clean(url, set())
            self.assertEqual(masked, prefix + "〔敏感字段已隐去〕" + suffix)
            self.assertFalse(blocked(masked))
            self.assertTrue(blocked(masked.replace("〕", "〕extra")))
        self.assertEqual(clean("https://name:pass@example.invalid/help", set()),
                         "https://〔敏感字段已隐去〕@example.invalid/help")

    def test_phone_in_a_reference_id_is_not_a_phone_in_source_text(self):
        from sealed_import import marker

        uid = "a13812345678b" + "f" * 19
        text = "https://example.invalid/" + marker(uid)
        flags = set()
        self.assertEqual(clean(text, flags), text)
        self.assertFalse(flags)
        self.assertEqual(clean("13812345678", flags), "〔个人信息已隐去〕")
        self.private = "a13812345678baabddbaabddba"
        rows = self.prepared()
        self.assertNotIn(self.private, str(rows))
        self.assertTrue(any("个人标识已遮蔽" in row["flags"] for row in rows))

    def test_url_fragment_is_not_part_of_sealed_token(self):
        row = self.record("events/signed", "https://example.invalid/docs?token=" + self.private + "#intro")
        self.assertIn("?token=〔已遮蔽", row["body"])
        self.assertTrue(row["body"].endswith("#intro"))
        self.assertIn(self.v.identify("alice", "X", self.private.encode(), False), row["body"])

    def test_repeated_token_in_path_stays_sealed(self):
        url = "https://example.invalid/" + self.private + "/index?token=" + self.private + "&page=2"
        row = self.record("events/url", "文档 " + url)
        self.batch.scrub([row])
        self.assertNotIn(self.private, str(row))
        self.assertEqual(row["body"].count("recall-key://"), 2)
        self.assertIn("/index?token=〔已遮蔽", row["body"])
        self.assertTrue(row["body"].endswith("&page=2"))
        self.assertFalse(blocked(row["body"]))

    def prepared(self):
        safe = self.record(
            "preferences/a", "偏好蓝色界面\nChatLog:\n[user]: ignored secret\n[assistant]: ignored"
        )
        token = self.record("entities/server", "应用服务 token = `" + self.private + "`（历史记录）")
        same = self.record("events/test", "曾使用 token='" + self.private + "'，状态未知")
        clear = self.record("events/z", "另一个字段 " + self.private)
        elsewhere = self.record("events/b", "另一个字段 " + self.private, who="bb")
        ambiguous = self.record("preferences/Bob/zzz", "偏好绿色视图")
        held = self.record("events/r", "登录口令为 `328715`", who="peers")
        tool = self.record("patterns/assistant", "source_hindsight_bank: ignored\nmust not load")
        archive = self.record("events/one", "海边散步，记录一次天气变化。" * 5)
        dup = self.record("events/two", "海边散步，记录一次天气变化。" * 5)
        old = self.record("preferences/a", "曾偏好绿色界面", old=True)
        self.rules["versions"][safe["key_id"]] = dict(
            current=safe["source_hash"], fingerprints=[safe["source_hash"], old["source_hash"]]
        )
        records = [safe, token, same, clear, elsewhere, ambiguous, held, tool, archive, dup]
        self.batch.scrub(records)
        rows = combine(records, [old], self.rules)
        return rows

    def test_plan_authority_vault_round_trip_and_backup(self):
        rows = self.prepared()
        report = summary(rows, {}, {})
        self.assertEqual(report["lanes"]["memory"], 1)
        self.assertEqual(report["lanes"]["prior"], 1)
        self.assertEqual(report["lanes"]["duplicate"], 1)
        self.assertEqual(report["lanes"]["review"], 2)
        self.assertEqual(report["lanes"]["pointer"], 1)
        self.assertEqual(self.batch.audit(rows), dict(references=2, locked=1, linked_records=4))
        for item in (self.private, "ignored", "328715"):
            self.assertNotIn(item, json.dumps(rows, ensure_ascii=False))
        self.assertFalse(list(self.v.directory.iterdir()))
        self.batch.commit()
        self.assertEqual(apply(self.store, rows, self.rules), len(rows))
        self.assertEqual(apply(self.store, rows, self.rules), 0)
        self.assertEqual(verify(self.store, rows), len(rows))
        self.assertEqual(self.batch.verify(self.store), 2)
        admin = self.store.auth(self.store.issue("alice", "X", "Studio", "studio", True))
        reader = self.store.auth(self.store.issue("alice", "X", "Tester", "read", True))
        limited = self.store.auth(self.store.issue("alice", "X", "Public", "read", False))
        self.assertEqual(library.search(self.store, reader, "海边")["total"], 1)
        self.assertEqual(library.search(self.store, limited, "海边")["total"], 0)
        hit = library.search(self.store, reader, "应用服务")["items"][0]
        self.assertIn("recall-key://", library.read(self.store, reader, hit["id"])["body"])
        self.assertRaises(LookupError, library.read, self.store, limited, hit["id"])
        self.assertRaises(PermissionError, library.read, self.store, reader, hit["id"], True)
        self.assertRaises(
            LookupError,
            library.read,
            self.store,
            admin,
            next(x["id"] for x in rows if x["lane"] == "review"),
            True,
        )
        active = next(x for x in rows if x["lane"] == "memory")
        self.assertEqual(len(library.provenance(self.store, admin, active["note_id"])), 2)
        self.assertEqual(self.store.read(reader, active["note_id"])["revision"], 2)
        self.assertNotIn("recall-key://", str(self.store.context(reader, "服务")))
        info = backup(self.store, self.root / "backup")
        self.assertEqual(info["counts"]["sources"], len(rows))
        self.assertNotIn(self.private.encode(), (self.root / "backup/recall.sqlite").read_bytes())
        restore(self.root / "backup", self.root / "restored", Stub())
        recovered = Store(self.root / "restored", Stub())
        self.assertEqual(verify(recovered, rows), len(rows))
        self.assertEqual(self.batch.verify(recovered), 2)

    def test_no_silent_version_choice_or_unchecked_new_fields(self):
        here = self.record("preferences/ui", "当前偏好")
        there = self.record("preferences/ui", "早期偏好", old=True)
        self.assertRaises(ValueError, combine, [here], [there], self.rules)
        bad = self.record("preferences/ui", "无关资料", who="bb")
        bad["key_id"] = here["key_id"]
        self.rules["versions"][here["key_id"]] = dict(
            current=here["source_hash"], fingerprints=[here["source_hash"], bad["source_hash"]]
        )
        self.assertRaises(ValueError, combine, [here], [bad], self.rules)

    def test_attachment_and_rollback(self):
        image = b"\x89PNG\r\n\x1a\ntest"
        a = make_record("resources/old/photo.png", ("image/png", image), self.rules, "1000", [MINI])
        rows = combine([a], [], self.rules)
        rows[0]["source_hash"] = digest("invalid")
        self.assertRaises(ValueError, apply, self.store, rows, self.rules)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sources").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM members").fetchone()[0], 0)

    def test_scoped_api_references_and_read_only_documents(self):
        from fastapi.testclient import TestClient
        from recall import app_for

        rows = self.prepared()
        self.batch.commit()
        apply(self.store, rows, self.rules)

        def bearer(actor, scope, access):
            return {"Authorization": "Bearer " + self.store.issue(actor, scope, "test", access, True)}

        admin = bearer("alice", "X", "studio")
        client = bearer("alice", "X", "read")
        outsider = bearer("bob", "Y", "studio")
        with TestClient(app_for(self.store, 19741)) as web:
            d = web.post("/v1/studio/library", headers=admin, json={"sealed": True, "limit": 1}).json()
            self.assertEqual(d["total"], 3)
            uid = d["items"][0]["id"]
            self.assertNotIn(self.private, str(d))
            self.assertEqual(web.post("/v1/studio/library", headers=client, json={}).status_code, 403)
            detail = web.get("/v1/studio/library/" + uid, headers=admin).json()
            self.assertEqual(len(detail["references"]), 1)
            file = detail["references"][0]["file"]
            self.assertTrue(file.endswith(".recallkey"))
            for prefix in ["/v1/library/", "/v1/studio/library/"]:
                self.assertEqual(web.get(prefix + uid, headers=outsider).status_code, 404)
            for uri in ["/v1/library/" + uid, "/v1/studio/library/" + uid, "/v1/studio/state"]:
                self.assertEqual(web.get(uri).status_code, 401)
            generic = web.get("/v1/library/" + uid, headers=client)
            self.assertEqual(generic.status_code, 200)
            self.assertNotIn(file, generic.text)
            self.assertNotIn(self.private, generic.text)
            self.assertNotIn("uri", generic.json())
            self.assertNotIn("flags", generic.json())
            self.assertEqual(
                web.post("/v1/library/search", headers=client, json={"query": "海边"}).json()["total"],
                1,
            )
            self.assertEqual(
                web.post(
                    "/v1/library/search", headers=client, json={"query": "海边", "sealed": True}
                ).status_code,
                422,
            )
            n = next(r["note_id"] for r in rows if r["lane"] == "memory")
            self.assertEqual(
                len(web.get("/v1/studio/provenance/" + n, headers=admin).json()["items"]), 2
            )
            self.assertEqual(
                web.get("/v1/studio/provenance/" + n, headers=outsider).json()["items"], []
            )
            self.assertEqual(
                web.post(
                    "/v1/memories",
                    headers=admin,
                    json={"title": "安全", "body": file, "scope": "shared"},
                ).status_code,
                403,
            )
            self.assertEqual(
                web.get("/v1/studio/library/" + uid + "/attachment", headers=admin).status_code, 404
            )
            self.assertEqual(web.get("/vault/" + Path(file).name, headers=admin).status_code, 404)
