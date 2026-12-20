"""Isolated end-to-end image contracts. Only synthetic pixels and mocked provider replies."""

import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import agent_models as models
import agent_policy
import image_features as features
import image_legacy as legacy
import image_library as library
import keeper
from memory import Store, new_id, stamp
from recall import app_for
import snapshots
import test_agent_pipeline as pipeline
import test_project_draft
from test_store import Stub
from test_vision_native import png, chunk
import test_web_portal


def fixture(**kw):
    return models.Reply(
        dict(
            dict(
                caption="蓝色背景右侧有门店排名", ocr="青松门店\nVIP 4729", labels=["门店", "看板"]
            ),
            **kw,
        ),
        pipeline.USAGE,
        models.VERSIONS["flash"][-1],
    )


class Signals:
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not features.available():
            if sys.platform != "darwin":
                raise unittest.SkipTest("Requires macOS ImageIO for real upload tests")
            directory = tempfile.TemporaryDirectory()
            cls.addClassCleanup(directory.cleanup)
            tool = Path(directory.name) / "image"
            subprocess.run(
                [
                    "xcrun",
                    "swiftc",
                    "-O",
                    "-module-cache-path",
                    str(tool.parent / "modules"),
                    str(Path(__file__).resolve().parents[1] / "mac/Vision.swift"),
                    "-o",
                    str(tool),
                ],
                check=True,
                timeout=180,
            )
            cls.enterClassContext(patch.dict(os.environ, RECALL_IMAGE_HELPER=str(tool)))
        cls.raw = png(340, 182, extra=chunk(b"tEXt", b"Comment\0synthetic-metadata"))
        cls.image = features.encode(cls.raw)


class Gallery(Signals, unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.home / "Recall/data", Stub())
        self.key = self.store.issue("A", "project", "Studio", "studio", True)
        self.reader = self.store.issue("A", "project", "Codex", "read", True)
        self.writer = self.store.issue("A", "project", "Hermes", "write", True)
        self.remote = self.enterContext(
            patch.object(models, "describe_image", return_value=fixture())
        )
        self.app = app_for(self.store, 19741, agent_providers=pipeline.PROVIDERS)
        self.http = self.enterContext(TestClient(self.app))
        self.http.headers["Authorization"] = "Bearer " + self.key

    def request(self, op, *, key=None, code=200, **payload):
        r = self.http.post(
            "/v1/studio/images",
            json=dict(op=op, **payload),
            headers={"Authorization": "Bearer " + (key or self.key)},
        )
        self.assertEqual(r.status_code, code, r.text[:140])
        return r.json()

    def upload(self, **kw):
        return self.request("upload", image=self.image, **kw)["item"]

    def client(self, key, query="青松门店", code=200):
        r = self.http.post(
            "/v1/images/search", json={"query": query}, headers={"Authorization": "Bearer " + key}
        )
        self.assertEqual(r.status_code, code)
        return r.json()

    def mcp(self, key):
        r = self.http.post(
            "/mcp",
            headers={
                "Host": "127.0.0.1:19741",
                "Authorization": "Bearer " + key,
                "Accept": "application/json, text/event-stream",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "recall_search",
                    "arguments": {"query": "青松门店", "target": "images"},
                },
            },
        )
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("thumbnail", r.text)
        self.assertNotIn(self.image[:50], r.text)
        return r.text

    def wait(self, uid, *, key=None):
        for _ in range(200):
            item = self.request("get", id=uid, key=key)["item"]
            if item["status"] != "pending":
                return item
            time.sleep(0.02)
        self.fail("worker timeout")

    def analyze(self, item):
        task = self.request("analyze", id=item["id"], version=item["version"], consent=True)["item"]
        self.assertEqual(task["status"], "pending")
        return self.wait(item["id"])

    def test_upload_duplicate_and_nonpersisting_reference(self):
        before = self.request("search", image=self.image)
        self.assertEqual(before["total"], 0)
        self.assertFalse(before["engine"]["local"] or before["engine"]["ocr"])
        self.assertTrue(before["engine"]["vlm"])
        item = self.upload(title="青松门店")
        self.assertEqual(item["status"], "local")
        self.assertFalse(item["protected"] or item["enabled"])
        duplicate = self.request("upload", image=self.image, title="换名")
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["item"], item)
        self.assertEqual(self.request("list")["total"], 1)
        self.assertEqual(self.request("get", id=item["id"])["image"], self.image)
        self.assertNotIn(b"synthetic-metadata", base64.b64decode(item["thumbnail"]))
        other = self.request("upload", image=features.encode(png(340, 182, layout=2)))["item"]
        scaled = features.encode(png(170, 91))
        for q in ("", "青松门店"):
            result = self.request("search", image=scaled, query=q)
            self.assertEqual([i["id"] for i in result["items"]], [item["id"]])
        self.assertFalse(self.request("similar", id=item["id"])["items"])
        self.assertFalse(self.request("search", image=scaled, query="订单 9481")["items"])
        self.request("upload", image=scaled)
        self.assertEqual(self.request("similar", id=item["id"])["total"], 1)
        self.request("delete", id=other["id"])
        self.request("get", id=other["id"], code=404)
        self.assertFalse(self.client(self.reader)["items"])
        self.remote.assert_not_called()

    def test_explicit_cloud_consent_accounting_and_mcp(self):
        item = self.upload()
        uid = item["id"]
        for args, status in (
            ({}, 422),
            ({"consent": 1}, 422),
            ({"consent": False}, 403),
            ({"consent": True, "model": "any"}, 422),
        ):
            self.request("analyze", id=uid, code=status, **args)
        self.remote.assert_not_called()
        result = self.analyze(item)
        self.assertEqual(result["status"], "ready", result["diagnostic"])
        self.assertEqual(result["usage"], pipeline.USAGE)
        self.assertEqual(result["model"], models.VERSIONS["flash"][-1])
        self.assertEqual(result["origin"], "cloud")
        self.assertFalse(result["enabled"])
        provider, jpeg = self.remote.call_args.args
        self.assertIs(provider, pipeline.PROVIDERS["flash"])
        self.assertTrue(jpeg.startswith(b"\xff\xd8\xff"))
        self.assertNotIn(b"synthetic-metadata", jpeg)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT preview FROM pictures").fetchone()[0], jpeg)
            (row,) = keeper.report(db, ("project", "A"))["rows"]
            self.assertEqual(
                (row["goal"], row["calls"], row["inputs"], row["outputs"]), ("图片识别", 1, 140, 40)
            )
        for q in ("青松门店", "4729", "看板", "门店排名"):
            self.assertEqual(self.request("search", query=q)["items"][0]["id"], uid)
        self.assertFalse(self.request("search", query="4728")["items"])
        self.assertNotIn(uid, self.mcp(self.reader))
        self.request("access", id=uid, version=item["version"], enabled=True, code=409)
        shared = self.request("access", id=uid, version=result["version"], enabled=True)["item"]
        self.assertIn(uid, self.mcp(self.reader))
        for key in (self.reader, self.writer):
            (row,) = self.client(key)["items"]
            self.assertEqual(
                set(row),
                {
                    "id",
                    "target",
                    "title",
                    "caption",
                    "labels",
                    "ocr",
                    "matched",
                    "width",
                    "height",
                    "score",
                },
            )
            self.assertEqual(row["target"], "images")
            self.request("get", id=uid, key=key, code=403)
        self.request("access", id=uid, enabled=False)
        self.assertNotIn(uid, self.mcp(self.writer))
        self.assertFalse(self.client(self.reader)["items"])
        self.request("edit", id=uid, version=shared["version"], caption="测试", code=409)
        self.request("access", id=uid, enabled=True)
        corrected = self.request("edit", id=uid, caption="修订说明")["item"]
        self.assertFalse(corrected["enabled"] or corrected["ocr"] or "看板" in corrected["labels"])
        self.assertEqual(corrected["origin"], "manual")
        self.assertFalse(self.request("search", query="4729")["items"])
        self.assertEqual(self.remote.call_count, 1)

    def test_color_shape_and_ocr_code_search(self):
        uid = self.upload()["id"]
        self.request("edit", id=uid, caption="蓝色背景的黄色圆形，右侧有编号 VIP 4729。")
        for query in (
            "黄圆圈",
            "黄色的圆形",
            "VIP4729",
            "VIP-4729",
            "编号 4729",
            "ＶＩＰ　４７２９",
        ):
            found = self.request("search", query=query)["items"]
            self.assertEqual([r["id"] for r in found], [uid], query)
        for query in ("VIP472", "VIP 4728", "XYZ 4729", "蓝色圆形"):
            self.assertFalse(self.request("search", query=query)["items"], query)
        self.remote.assert_not_called()

    def test_single_picture_question_is_ephemeral_and_scoped(self):
        it = self.upload(title="单图验证标记")
        prompt = "图中销量最高的是哪家店？"
        args = dict(id=it["id"], version=it["version"], question=prompt, consent=True)
        answer = "柚子店最高，榜单为 78 台。"
        with patch.object(
            models,
            "question_image",
            return_value=models.Reply(
                {"answer": answer, "sensitive": False}, pipeline.USAGE, models.VERSIONS["flash"][-1]
            ),
        ) as question:
            for change, code in (
                ({"consent": False}, 403),
                ({"consent": "yes"}, 422),
                ({"question": "密钥是什么"}, 400),
                ({"version": 8}, 409),
                ({"url": "https://example.invalid"}, 422),
            ):
                self.request("question", **dict(args, **change), code=code)
            self.request("question", **args, key=self.reader, code=403)
            question.assert_not_called()
            output = self.request("question", **args)
            self.assertEqual(output["answer"], answer)
            self.assertEqual(output["usage"], pipeline.USAGE)
            model, pixels, text = question.call_args.args
            self.assertIs(model, pipeline.PROVIDERS["flash"])
            self.assertTrue(pixels.startswith(b"\xff\xd8\xff"))
            self.assertNotIn(b"synthetic-metadata", pixels)
            self.assertEqual(text, prompt)
        with self.store.db() as db:
            summary = keeper.report(db, ("project", "A"))["rows"]
            self.assertEqual([row["goal"] for row in summary], ["图片问答"])
            for table in (
                "pictures",
                "agent_ledger",
                "picture_calls",
                "agent_dispatch",
                "notes",
                "calls",
            ):
                for row in db.execute("SELECT * FROM " + table):
                    for value in row:
                        if isinstance(value, str):
                            self.assertNotIn(answer, value)
                            self.assertNotIn(prompt, value)
        self.assertEqual(self.wait(it["id"]), it)
        self.remote.assert_not_called()

    def test_question_answer_is_discarded_on_delete_and_usage_retained(self):
        item = self.upload()

        def late(*_):
            with self.store.db(True) as db:
                db.execute("DELETE FROM pictures WHERE id=?", (item["id"],))
            return models.Reply(
                dict(answer="不返回回答", sensitive=False),
                pipeline.USAGE,
                models.VERSIONS["flash"][-1],
            )

        with patch.object(models, "question_image", side_effect=late):
            error = self.request(
                "question",
                id=item["id"],
                version=item["version"],
                question="图中是什么？",
                consent=True,
                code=409,
            )
            self.assertNotIn("不返回回答", str(error))
        self.wait_ledger()

    def test_question_sensitive_reply_closes_share(self):
        uid = self.upload(title="青松门店")["id"]
        item = self.request("access", id=uid, enabled=True)["item"]
        self.assertTrue(self.client(self.reader)["items"])
        with patch.object(
            models,
            "question_image",
            return_value=models.Reply(
                dict(answer="不应出现", sensitive=True),
                pipeline.USAGE,
                models.VERSIONS["flash"][-1],
            ),
        ):
            data = self.request(
                "question", id=uid, version=item["version"], question="图上写什么？", consent=True
            )
        self.assertTrue(data["protected"])
        self.assertNotIn("不应出现", str(data))
        self.assertFalse(self.client(self.reader)["items"])
        self.request("analyze", id=uid, consent=True, code=403)

    def test_scope_and_private_credentials(self):
        uid = self.upload(title="青松门店")["id"]
        self.request("access", id=uid, enabled=True)
        for u, p in (("B", "project"), ("A", "other")):
            reader = self.store.issue(u, p, "Other", "read", True)
            self.assertFalse(self.client(reader)["items"])
            actor = self.store.issue(u, p, "Studio", "studio", True)
            self.assertFalse(self.request("list", key=actor)["items"])
            for op, args in (
                ("get", {}),
                ("similar", {}),
                ("delete", {}),
                ("analyze", {"consent": True}),
                ("access", {"enabled": True}),
                ("edit", {"caption": "另一个人"}),
            ):
                self.request(op, id=uid, code=404, key=actor, **args)
        shared = self.store.issue("A", "project", "Public", "read")
        self.client(shared, code=403)
        self.client(self.key, code=403)
        self.assertEqual(self.client(self.reader)["items"][0]["id"], uid)
        with self.store.db(True) as db:
            db.execute("DELETE FROM members WHERE project='project' AND user='A'")
        self.client(self.reader, code=403)
        self.request("get", id=uid, code=403)
        self.remote.assert_not_called()

    def test_malformed_and_oversize_do_not_echo(self):
        for data in (
            {"image": "not-base64:untrusted-data"},
            {"image": features.encode(b"\xff\xd8\xffuntrusted-data")},
            {"image": features.encode(b"GIF89auntrusted-data")},
            {"image": self.image, "title": "untrusted-data\u202e"},
        ):
            error = self.request("upload", code=400, **data)
            self.assertNotIn("untrusted-data", str(error))
        self.request("search", code=400)
        self.request("upload", image=self.image, path="/example", code=422)
        self.request("search", query="x", limit=True, code=422)
        self.request("upload", image="x" * features.MAX_MESSAGE, code=413)
        self.request("upload", image=features.encode(b"q" * (features.MAX_UPLOAD + 1)), code=400)
        self.request("upload", image=self.image, title="sk-proj-" + "X" * 60, code=400)
        self.assertFalse(self.request("list")["items"])
        self.remote.assert_not_called()

    def test_provider_error_retry_and_protected_result(self):
        uid = self.upload()["id"]
        manual = self.request("edit", id=uid, caption="原有说明")["item"]
        self.remote.side_effect = models.CallError("timeout")
        failed = self.analyze(manual)
        self.assertEqual(failed["status"], "partial")
        self.assertEqual(failed["caption"], manual["caption"])
        self.assertIn("超时", failed["diagnostic"])
        self.request("retry", id=uid, consent=False, code=403)
        self.assertEqual(self.remote.call_count, 1)
        self.remote.side_effect = None
        self.remote.return_value = fixture(ocr="sk-proj-" + "a" * 52)
        self.request("retry", id=uid, consent=True)
        item = self.wait(uid)
        self.assertTrue(item["protected"])
        self.assertFalse(item["ocr"])
        self.assertEqual(item["usage"], pipeline.USAGE)
        self.request("retry", id=uid, consent=True, code=403)
        self.request("access", id=uid, enabled=True, code=403)
        self.assertEqual(self.remote.call_count, 2)
        new = self.request("edit", id=uid, caption="已修订")["item"]
        self.assertTrue(new["protected"])
        self.request("analyze", id=uid, consent=True, code=403)

    def test_restricted_title_and_budget_prevent_dispatch(self):
        uid = self.upload(title="住址信息")["id"]
        self.request("analyze", id=uid, consent=True, code=403)
        self.request("access", id=uid, enabled=True, code=403)
        self.request("delete", id=uid)
        item = self.upload()
        with self.store.db(True) as db:
            limits = agent_policy.Limits(task_tokens=0)
            db.execute(
                "INSERT INTO agent_settings VALUES(?,?,?,?)",
                ("project", "A", limits.model_dump_json(), stamp()),
            )
        self.assertIn("预算", self.analyze(item)["diagnostic"])
        self.remote.assert_not_called()

    def delayed(self):
        start, finish = Event(), Event()
        self.addCleanup(finish.set)

        def send(*args):
            start.set()
            if not finish.wait(10):
                raise TimeoutError
            return fixture()

        self.remote.side_effect = send
        return start, finish

    def test_inflight_edit_does_not_get_overwritten(self):
        start, finish = self.delayed()
        uid = self.upload()["id"]
        self.request("analyze", id=uid, consent=True)
        self.assertTrue(start.wait(3))
        self.request("retry", id=uid, consent=True, code=409)
        self.request("access", id=uid, enabled=True, code=403)
        self.request("edit", id=uid, caption="手动勘误")
        finish.set()
        self.wait_ledger()
        self.assertEqual(self.wait(uid)["caption"], "手动勘误")
        self.assertEqual(self.remote.call_count, 1)

    def wait_ledger(self):
        for _ in range(100):
            with self.store.db() as db:
                row = db.execute("SELECT status,total_tokens FROM agent_ledger").fetchone()
            if row and row[0] != "running":
                self.assertEqual(tuple(row), ("interrupted", 180))
                return
            time.sleep(0.03)
        self.fail("missing or pending usage")

    def test_deletion_cancels_queued_and_discards_inflight(self):
        start, finish = self.delayed()
        first = self.upload()["id"]
        second = self.request("upload", image=features.encode(png(210, 140, layout=2)))["item"][
            "id"
        ]
        self.request("analyze", id=first, consent=True)
        self.assertTrue(start.wait(3))
        self.request("analyze", id=second, consent=True)
        self.request("delete", id=second)
        self.request("delete", id=first)
        finish.set()
        self.wait_ledger()
        self.assertFalse(self.request("list")["items"])
        self.assertEqual(self.remote.call_count, 1)

    def test_logout_invalidates_pending_consent(self):
        start, finish = self.delayed()
        first = self.upload()["id"]
        second = self.request("upload", image=features.encode(png(240, 150)))["item"]["id"]
        self.request("analyze", id=first, consent=True)
        self.assertTrue(start.wait(3))
        self.request("analyze", id=second, consent=True)
        self.assertEqual(self.http.post("/v1/studio/logout", json={}).status_code, 200)
        finish.set()
        self.wait_ledger()
        new = self.store.issue("A", "project", "Studio", "studio", True)
        for uid in (first, second):
            item = self.wait(uid, key=new)
            self.assertFalse(item["caption"] or item["enabled"])
            self.assertIn("中断", item["diagnostic"])
        self.assertEqual(self.remote.call_count, 1)

    def test_snapshot_strips_sharing_and_never_replays(self):
        first = self.upload(title="青松门店")["id"]
        self.request("access", id=first, enabled=True)
        other = self.request("upload", image=features.encode(png(244, 141)))["item"]["id"]
        with self.store.db(True) as db:
            db.execute("UPDATE pictures SET job=? WHERE id=?", (new_id(), other))
        snapshots.backup(self.store, self.home / "snap")
        result = snapshots.restore(self.home / "snap", self.home / "restore", Stub())
        self.assertEqual(result["counts"]["pictures"], 2)
        restored = Store(self.home / "restore", Stub())
        with restored.db() as db:
            self.assertFalse(
                db.execute("SELECT 1 FROM pictures WHERE enabled OR job IS NOT NULL").fetchall()
            )
            self.assertEqual(
                db.execute("SELECT original FROM pictures WHERE id=?", (first,)).fetchone()[0],
                self.raw,
            )
        with TestClient(app_for(restored, 19741, agent_providers=pipeline.PROVIDERS)):
            pass
        self.assertEqual(self.client(self.reader)["items"][0]["id"], first)
        self.remote.assert_not_called()

    def test_verified_attachment_review_and_forget_only_index(self):
        cfg = self.home / "Recall/config"
        cfg.mkdir(mode=0o700)
        for name, values in (
            ("studio", {"user": "A", "project": "project"}),
            ("ov-policy", {"spaces": {"review": ["Review", "Archive"]}}),
        ):
            p = cfg / (name + ".json")
            p.write_text(json.dumps(values))
            p.chmod(0o600)
        # Freeze the real decoder path before redirecting the operator account to the fixture.
        self.enterContext(patch.dict(os.environ, RECALL_IMAGE_HELPER=str(features.executable())))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch.dict("os.environ", RECALL_PROFILE=str(self.home)))
        self.store.issue("Review", "Archive", "private", "read", True)
        area = legacy.scope(self.home)
        src = new_id()
        with self.store.db(True) as db:
            db.execute(
                "INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    src,
                    "key",
                    hashlib.sha256(self.raw).hexdigest(),
                    "unused",
                    "[]",
                    stamp(),
                    stamp(),
                    "Archive",
                    "Review",
                    "private",
                    "document",
                    "asset",
                    "附件",
                    "",
                    "",
                    "",
                    "[]",
                    stamp(),
                ),
            )
            db.execute("INSERT INTO source_blobs VALUES(?,?,?)", (src, "image/png", self.raw))
        for placeholder in (
            "Image summary generation failed",
            "unsupported image",
            "sk-proj-" + "X" * 72,
        ):
            self.assertEqual(legacy.existing_caption(placeholder), "")
        desc = {src: "旧版描述里的远山和湖水"}
        self.assertEqual(
            legacy.build(self.store, area, desc), dict(archived=1, indexed=1, inherited=1)
        )
        self.assertEqual(legacy.build(self.store, area, desc)["indexed"], 0)
        self.assertFalse(self.request("list")["items"])
        t = self.store.issue("A", "project", library.REVIEW, "ticket", True, ttl=120)
        auth = self.http.post("/v1/login", json={"ticket": t}).json()["token"]
        self.assertLessEqual(self.store.auth(auth)["expires"], time.time() + 900)
        result = self.request("list", key=auth)
        self.assertTrue(result["review"])
        (item,) = result["items"]
        self.assertTrue(item["legacy"])
        self.assertEqual(item["origin"], "ov")
        uid = item["id"]
        self.request("get", id=uid, code=404)
        self.assertEqual(self.request("get", id=uid, key=auth)["image"], self.image)
        self.request("upload", image=self.image, key=auth, code=403)
        self.request("edit", id=uid, caption="不应写入", key=auth, code=403)
        self.request("access", id=uid, enabled=True, key=auth, code=403)
        with self.store.db(True) as db:
            db.execute("UPDATE sources SET scope='shared' WHERE id=?", (src,))
        self.assertFalse(self.request("list", key=auth)["items"])
        with self.store.db(True) as db:
            db.execute("UPDATE sources SET scope='private' WHERE id=?", (src,))
        self.request("delete", id=uid, key=auth)
        self.assertFalse(self.request("list", key=auth)["items"])
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT data FROM source_blobs").fetchone()[0], self.raw)
        with self.store.db(True) as db:
            db.execute("UPDATE source_blobs SET data=? WHERE id=?", (png(244, 144), src))
        with self.assertRaises(ValueError):
            legacy.build(self.store, area, desc)
        self.remote.assert_not_called()


@unittest.skipUnless(os.getenv("RECALL_TEST_PROJECT_HOSTS") == "1", "installed hosts")
class LiveClients(Signals, test_project_draft.HostLab):
    def test_codex_and_hermes_search_the_real_gallery(self):
        def send(**body):
            r = self.http.post(
                "/v1/studio/images", json=body, headers={"Authorization": "Bearer " + self.studio}
            )
            self.assertEqual(r.status_code, 200)
            return r.json()["item"]

        args = dict(query="蓝色风车", limit=1, target="images")
        uid = send(op="upload", image=self.image, title="样本")["id"]
        send(op="edit", id=uid, caption="窗边有一架蓝色风车。")
        self.assertFalse(self.client.search(**args))
        send(op="access", id=uid, enabled=True)
        expected = self.client.search(**args)
        self.assertEqual([it["id"] for it in expected], [uid])
        self.assertFalse({"image", "thumbnail", "preview"} & set(expected[0]))
        self.run_hosts(lambda _: dict(args, expected_images=expected))
        send(op="access", id=uid, enabled=False)
        self.assertFalse(self.client.search(**args))
        self.inference.assert_not_called()


class WebImages(Signals, unittest.TestCase):
    setUp = test_web_portal.WebTests.setUp
    load = test_web_portal.WebTests.load
    config = test_web_portal.WebTests.config
    signed = test_web_portal.WebTests.signed
    post = test_web_portal.WebTests.post
    mode = test_web_portal.WebTests.mode
    code = test_web_portal.WebTests.code
    pair = test_web_portal.WebTests.pair
    login = test_web_portal.WebTests.login

    def test_https_private_gallery_and_text_only_network(self):
        self.assertEqual(self.post("images", {"op": "list"}).status_code, 401)
        self.login()
        for name in ("images.css", "images.js"):
            r = self.http.get("/" + name, headers=self.headers)
            self.assertEqual(r.status_code, 200)
        # Exercise an actual payload over the ordinary 64 KiB text limit.
        pixels = png(300, 160, extra=chunk(b"tEXt", b"Comment\0" + b"A" * 55000))
        upload = {"op": "upload", "image": features.encode(pixels), "title": "青松门店"}
        self.assertGreater(len(json.dumps(upload)), 65536)
        r = self.post("images", upload)
        self.assertEqual(r.status_code, 200, r.text[:100])
        uid = r.json()["item"]["id"]
        self.assertEqual(
            self.post("images", {"op": "get", "id": uid}).json()["image"], upload["image"]
        )
        self.assertEqual(self.post("search", upload).status_code, 413)
        self.assertEqual(
            self.post("images", {"op": "upload", "image": "A" * features.MAX_MESSAGE}).status_code,
            413,
        )
        read = lambda: self.http.post(
            "/v1/images/search", headers={"X-API-Key": self.api}, json={"query": "青松门店"}
        )
        self.assertEqual(read().json(), {"items": []})
        self.assertEqual(
            self.post("images", {"op": "access", "id": uid, "enabled": True}).status_code, 200
        )
        result = read().json()["items"]
        self.assertEqual([r["id"] for r in result], [uid])
        self.assertNotIn("thumbnail", result[0])
        self.assertEqual(
            self.http.post(
                "/v1/studio/images", headers={"X-API-Key": self.api}, json={"op": "list"}
            ).status_code,
            404,
        )
        self.assertEqual(
            self.post("images", {"op": "analyze", "id": uid, "consent": True}).status_code, 403
        )
        self.assertEqual(
            self.http.post(
                "/studio/images",
                headers={**self.headers, "Origin": "https://other.test"},
                json={"op": "list"},
            ).status_code,
            403,
        )
        self.post("images", {"op": "access", "id": uid, "enabled": False})
        self.assertEqual(read().json(), {"items": []})
