"""Studio's optional one-shot model request must respect local-use restrictions."""

import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import agent_policy
from assist import Assistant, PROMPT
from memory import Store
from recall import app_for
from test_agent_lookup import Encoder


class RefineBoundaries(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(root, Encoder())
        token = self.store.issue("a", "lab", "Studio", "studio", True)
        self.actor = self.store.auth(token)
        self.headers = {"authorization": "Bearer " + token}
        assistant = Assistant("http://127.0.0.1:8765/fixture", "test", None)
        self.target = assistant.describe()
        self.enterContext(patch.object(Assistant, "config", return_value=assistant))
        self.response = dict(title="提议", body="周三复核。", kind="event"), {}
        self.model = self.enterContext(patch.object(Assistant, "complete", return_value=self.response))
        self.client = self.enterContext(TestClient(app_for(self.store, 19741, agent_providers={})))

    def send(self, text, **options):
        return self.client.post(
            "/v1/studio/refine", headers=self.headers,
            json=dict(self.target, consent=True, text=text, **options),
        )

    def source(self, text, *, actor=None, title="标题", **fields):
        n = self.store.save(actor or self.actor, dict(title=title, body=text, **fields))
        return dict(id=n["id"], revision=n["revision"])

    def protect(self, ref, enabled=True):
        with self.store.db(True) as db:
            agent_policy.protect(db, ("lab", "a"), agent_policy.Private(
                op="private", note=ref["id"], revision=ref["revision"], enabled=enabled,
            ))

    def test_legacy_free_text_and_new_unsaved_metadata(self):
        for text in (
            "仅供本人参考", "ＬＯＣＡＬ ＯＮＬＹ", "禁止外发", "https://example.test/普通页面",
            "a" * 1996 + "不可共享",
        ):
            with self.subTest(text=text[:20]):
                self.assertEqual(self.send(text).status_code, 400)
        self.assertEqual(self.send("甲" * 2001).status_code, 422)
        for key in ("title", "topic", "branch", "evidence"):
            with self.subTest(field=key):
                self.assertEqual(self.send("草稿内容", **{key: "仅本机"}).status_code, 403)
        self.model.assert_not_called()
        self.assertEqual(self.send("待确认" + "甲" * 1997).status_code, 200)
        self.assertEqual(self.model.call_count, 1)

    def test_edited_private_body_and_legacy_exact_copy_cannot_override_protection(self):
        text = "周三在会议室讨论。"
        local = self.source(text)
        other = self.source("变更安排。")
        self.protect(local)
        self.assertEqual(self.send("改为周五。", source=local).status_code, 403)
        self.assertEqual(self.send("  " + text + "\n").status_code, 403)
        self.assertEqual(self.send(text, source=other).status_code, 403)
        self.model.assert_not_called()
        self.protect(local, False)
        self.assertEqual(self.send(
            "改为周五。", source=local, title="未传标题", topic="未传主题",
            branch="feature/meeting", evidence="https://example.test/未传证据",
        ).status_code, 200)
        self.model.assert_called_once_with(PROMPT, "改为周五。")

    def test_explicit_restrictions_on_saved_fields_hold_after_edit(self):
        for i, fields in enumerate((
            dict(title="仅本人查阅"), dict(record=dict(topic="茶会", evidence="请勿外发")),
            dict(record=dict(topic="仅限内部"), status="draft"),
            dict(record=dict(topic="茶会", branch="do not forward")),
        )):
            with self.subTest(fields=fields):
                body = f"第{i}次检查。"
                source = self.source(body, **fields)
                self.assertEqual(self.send("编辑过的文字", source=source).status_code, 403)
                self.assertEqual(self.send(body).status_code, 403)
        source = self.source("请勿上传，整理讨论记录。")
        self.assertEqual(self.send("整理讨论记录。", source=source).status_code, 403)
        self.model.assert_not_called()

    def test_stale_archived_missing_and_foreign_sources_are_not_used(self):
        source = self.source("原稿")
        self.source("改稿", **source)
        archived = self.source("封存", status="archived")
        actor = self.store.auth(self.store.issue("b", "lab", "Studio", "studio", True))
        foreign = self.source("别人的资料", actor=actor, title="仅本人")
        missing = dict(source, id="0" * 32)
        for ref in (source, archived, foreign, missing):
            with self.subTest(source=ref):
                self.assertEqual(self.send("编辑文字", source=ref).status_code, 409)
        self.assertEqual(self.send("文字", source=dict(source, revision=0)).status_code, 422)
        self.model.assert_not_called()
        # Matching a different owner's private body must not reveal its existence.
        self.assertEqual(self.send("别人的资料").status_code, 200)

    def test_policy_change_during_dispatch_withholds_completed_suggestion(self):
        source = self.source("讨论初稿")

        def during(*_args):
            self.protect(source)
            return self.response

        self.model.side_effect = during
        reply = self.send("讨论初稿", source=source)
        self.assertEqual(reply.status_code, 403)
        self.assertNotIn("周三复核", reply.text)
        self.assertEqual(self.send("继续修改", source=source).status_code, 403)
        self.assertEqual(self.model.call_count, 1)
