"""Compatibility and privacy expectations for third-party connectors."""

import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from adapters.bridge import handle, Recall
from connect import provision
from memory import Store
from recall import app_for
from test_store import Stub


class ContractTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.store = Store(self.home, Stub())
        self.cfg = self.home / "source.json"
        token = self.store.issue("user", "project", "Toolkit", "write", True, True)
        self.cfg.write_text(json.dumps({"token": token, "url": "http://127.0.0.1:19741"}))
        self.cfg.chmod(0o600)
        self.writer = self.store.auth(token)
        self.headers = {"authorization": "Bearer " + token}
        self.note = dict(
            title="迁移前备份", body="保存备份后需要恢复验证。", kind="experience", scope="auto"
        )

    def test_relevant_context_window(self):
        from ranking import excerpt

        body = "这是临时说明" * 390 + "蓝杉演练在星期六启动"
        answer = excerpt(body, "蓝杉演练是什么时候", 0)
        self.assertIn("星期六", answer)
        self.assertLessEqual(len(answer), 500)
        self.assertEqual(excerpt("短文", "短", 0), "短文")
        latin = "x" * 900 + " passage without lexical overlap " + "x" * 750
        self.assertIn("passage", excerpt(latin, "语义检索", 3))
        self.store.save(self.writer, dict(title="排期", body=body))
        with patch.object(
            self.store.encoder, "encode", return_value=self.store.encoder.encode(body[:340])
        ):
            result = self.store.context(self.writer, "蓝杉演练")
            self.assertIn("星期六", result["text"])
            self.assertEqual(result["items"][0]["revision"], 1)

    def test_refresh_signal_is_scoped(self):
        user = self.store.auth(self.store.issue("user", "project", "Studio", "studio", True))
        other = self.store.auth(self.store.issue("guest", "project", "Studio", "studio", True))

        def current():
            return self.store.state(user)["version"]

        v = current()
        self.store.save(other, dict(self.note, scope="private"))
        self.store.search(other, "迁移前备份")
        self.assertEqual(v, current())
        note = self.store.save(other, dict(self.note, scope="shared"))
        self.assertNotEqual(v, current())
        v = current()
        self.store.save(other, dict(self.note, id=note["id"], revision=1, scope="private"))
        self.assertNotEqual(v, current())
        v = current()
        self.store.save(self.writer, dict(self.note, status="draft"))
        self.assertNotEqual(v, current())

    def test_discoverable_schema(self):
        with TestClient(app_for(self.store, 19741)) as http:
            manifest = http.get("/v1/manifest").json()
            schema = http.get(manifest["openapi"]).json()
            self.assertEqual(
                schema["components"]["securitySchemes"]["RecallBearer"]["scheme"], "bearer"
            )
            for op in manifest["operations"].values():
                method, path = op.split(" ")
                self.assertEqual(
                    schema["paths"][path][method.lower()]["security"], [{"RecallBearer": []}]
                )
            self.assertNotIn("project", str(manifest))
            r = http.post(
                "/v1/memories",
                json={"body": "private_test_payload", "owner": "wrong"},
                headers=self.headers,
            )
            self.assertEqual(r.status_code, 422)
            self.assertNotIn("private_test_payload", r.text)

    def test_local_preview_agrees_with_write(self):
        with TestClient(app_for(self.store, 19741)) as http:

            def preview(note):
                r = http.post("/v1/classify", json=note, headers=self.headers)
                self.assertEqual(r.status_code, 200)
                return r.json()

            self.assertEqual(preview(self.note)["scope"], "shared")
            for text in [
                "项目发布前先检查客户信息再迁移。",
                "发布前先检查个人文件再提交。",
                "项目规范要求先确认邮箱再清理。",
                "先检查，再提交，不要共享。",
            ]:
                self.assertEqual(preview(dict(self.note, body=text))["scope"], "private")
            with self.store.db() as db:
                for t in ["calls", "notes", "revisions"]:
                    self.assertEqual(db.execute("select count(*) from " + t).fetchone()[0], 0)
            saved = http.post("/v1/memories", json=self.note, headers=self.headers).json()
            self.assertEqual(saved["scope"], "shared")
            alternative = dict(self.note, body="备份后必须核对记录。")
            self.assertEqual(preview(alternative)["status"], "draft")
            self.assertEqual(
                http.post("/v1/memories", json=alternative, headers=self.headers).json()["scope"],
                "private",
            )
            key = self.store.issue("guest", "project", "Guest", "read")
            self.assertEqual(
                http.post(
                    "/v1/classify", json=self.note, headers={"authorization": "Bearer " + key}
                ).status_code,
                403,
            )
            no_auto = self.store.auth(self.store.issue("guest", "project", "GuestW", "write", True))
            self.assertEqual(self.store.classify(no_auto, self.note)["scope"], "private")
            self.assertEqual(self.store.classify(no_auto, alternative)["status"], "draft")

    def test_private_conflicts_not_exposed_between_members(self):
        different = self.store.auth(self.store.issue("B", "project", "UserB", "write", True, True))
        self.store.save(different, dict(self.note, scope="private", body="项目迁移后应核对文件。"))
        self.assertEqual(self.store.classify(self.writer, self.note)["scope"], "shared")
        self.assertEqual(self.store.save(self.writer, self.note)["scope"], "shared")

    def test_generated_configs_and_permissions(self):
        for kind in ("codex", "hermes", "mcp", "bridge"):
            root = self.home / kind
            provision(
                root,
                self.cfg,
                kind,
                self.home if kind == "codex" else None,
                capture="off" if kind == "mcp" else "explicit",
                author_id="123" if kind == "hermes" else None,
            )
            with self.assertRaises(FileExistsError):
                provision(root, self.cfg, kind)
            private = root / "recall.json"
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)
            self.assertEqual(private.stat().st_mode & 0o777, 0o600)
            for file in root.rglob("*"):
                if file.is_file() and file != private:
                    self.assertNotIn(Recall(self.cfg).token, file.read_text())
        self.assertEqual(Recall(self.home / "hermes/recall.json").author, "123")
        self.assertIn("UserPromptSubmit", (self.home / "codex/hooks.json").read_text())
        self.assertIn(
            "recall", tomllib.loads((self.home / "codex/config.toml").read_text())["mcp_servers"]
        )
        self.assertEqual(Recall(self.home / "mcp/recall.json").capture, "off")
        self.assertIn(
            "after_turn", json.loads((self.home / "bridge/bridge.json").read_text())["events"]
        )
        with self.assertRaises(ValueError):
            provision(self.home / "forbidden", self.cfg, "codex", capture="explicit")
        self.assertFalse((self.home / "forbidden").exists())

    def test_no_capture_without_scope(self):
        api = Recall(self.cfg)
        with patch.object(api, "request") as send:
            handle(api, dict(event="after_turn", text="记住：升级前应检查备份。", role="user"))
            handle(api, dict(event="before_turn", query="升级", agent_id="nested"))
            handle(
                api, dict(event="after_turn", text="记住：升级前应检查备份。", role="user", is_bot=True)
            )
            send.assert_not_called()
            api.capture = "explicit"
            send.return_value = {"status": "active"}
            handle(api, dict(event="after_turn", text="记住：升级前应检查备份。", role="user"))
            self.assertEqual(send.call_args.args[1]["scope"], "auto")
            send.reset_mock()
            api.capture = "drafts"
            handle(api, dict(event="after_turn", text="团队经验应保留备份。", role="user"))
            self.assertEqual(send.call_args.args[1]["status"], "draft")
            self.assertEqual(send.call_args.args[1]["scope"], "private")
