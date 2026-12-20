"""Two synthetic, separately paired hosts. No app, transcript, or model access."""

import json
import os
import secrets
import sqlite3
import sys
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

from adapters import Recall
from adapters.codex_hook import run
from adapters.recall import delivery, learning
from connect import provision
import learn_store
from test_agent import until
from test_project_draft import HostLab


class LearningPair(HostLab):
    def setUp(self):
        super().setUp()
        self.studio = self.store.issue("a", "lab", "Studio", "studio", True)
        self.workspace = self.home / "work"
        self.workspace.mkdir()
        self.manage("settings", enabled=True, policy="balanced", model="rules", threshold=.94)
        for channel in ("codex", "hermes"):
            token = self.store.issue("a", "lab", channel, "write", True)
            client = self.store.auth(token)["id"]
            self.manage("client", enabled=True, channel=channel, device=channel + " fixture", client=client)
            proof = secrets.token_hex(32)
            with self.store.db(True) as db:
                learn_store.pin(db, ("lab", "a"), client, proof)
            self.config.write_text(json.dumps(dict(url=self.url, token=token)))
            options = dict(cwd=self.workspace, learning_identity="codex_desktop") if channel == "codex" else {}
            root = provision(self.home / channel, self.config, channel, capture="off", learning=True, **options)
            cfg = root / "recall.json"
            cfg.write_text(json.dumps(dict(json.loads(cfg.read_text()), learning_proof=proof)))
        self.codex = self.home / "codex" / "recall.json"
        self.enterContext(patch.dict(os.environ, {"CODEX_HOME": str(self.codex.parent)}))
        with closing(sqlite3.connect(self.codex.parent / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id,source,thread_source,agent_path,attached_thread_parent_id,originator)")
            db.execute("INSERT INTO threads VALUES('main','vscode','user',NULL,NULL,'codex_work_desktop')")
        with patch.dict(sys.modules, {"agent.memory_provider": SimpleNamespace(MemoryProvider=object)}):
            from adapters.recall.provider import RecallProvider
        self.hermes = RecallProvider()
        self.hermes.initialize("primary", hermes_home=self.home / "hermes", platform="cli", agent_context="primary")
        self.enterContext(patch.object(delivery, "wake"))  # Advance the worker explicitly at each boundary.

    def manage(self, op="overview", **fields):
        if op != "overview":
            fields["version"] = self.manage()["version"]
        result = self.http.post("/v1/studio/learning", json=dict(op=op, **fields),
                                headers={"Authorization": "Bearer " + self.studio})
        result.raise_for_status()
        return result.json()

    def event(self, turn, message=None, **opts):
        data = dict(cwd=str(self.workspace), session_id="main", turn_id=turn)
        if message is not None:
            data.update(hook_event_name="UserPromptSubmit", prompt=message)
        else:
            data.update(hook_event_name="Stop", stop_hook_active=False, last_assistant_message="收到。")
        return run({**data, **opts}, self.codex)

    def test_decision_correction_and_undo_with_no_explicit_save(self):
        p, api = self.hermes, Recall(self.codex)
        plan = "我确认青枫项目先在甲机试运行。"
        change = "青枫项目试运行改在乙机，甲机方案作废。"
        p.on_turn_start(1, plan)
        self.assertEqual(p.sync_turn(plan, "收到。", session_id=p.session), {"status": "pending"})
        self.assertIsNone(p.sync_turn(plan, "收到。", session_id=p.session))
        delivery.flush(p.api)
        until(lambda: any(row["status"] == "added" for row in self.manage()["items"]))
        first = self.event("read", "继续青枫")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("甲机", first)
        self.assertNotIn("上线", first)
        self.assertFalse(self.event("change", change))
        self.event("change")
        self.event("change")
        delivery.flush(api)
        until(lambda: any(row["status"] == "updated" for row in self.manage()["items"]))
        new, old = self.manage()["items"]
        self.assertEqual((old["evidence"], old["channel"], old["revision"]), (plan, "hermes", 1))
        self.assertEqual((new["evidence"], new["channel"], new["revision"]), (change, "codex", 2))
        self.assertEqual(old["note"], new["note"])
        p.on_session_switch("new")
        p.on_turn_start(1, "继续青枫")
        second = p.prefetch("继续青枫")
        self.assertIn("乙机", second)
        self.assertFalse(any(text in second for text in ("甲机", "已发布", "已上线", "已完成")))
        for other in (("b", "lab"), ("a", "other")):
            actor = self.store.auth(self.store.issue(*other, "reader", "read", True))
            self.assertFalse(self.store.context(actor, "继续青枫", 4)["text"])
        self.manage("undo", ids=[new["id"]])
        p.on_turn_start(2, "继续青枫")
        final = p.prefetch("继续青枫")
        self.assertIn("甲机", final)
        self.assertNotIn("乙机", final)
        self.inference.assert_not_called()

    def test_scoped_defaults_and_unclear_references(self):
        for text, title in (("默认用中文输出周报。", "周报的默认语言"), ("日报默认采用英文。", "日报的默认语言")):
            claim = learning.analyze("user", text)
            self.assertEqual((claim["op"], claim["kind"], claim["subject"]), ("confirm", "preference", title))
            self.assertIsNone(learning.analyze("assistant", text))
        for text in ("试运行改在乙机，甲机方案作废。", "这个项目试运行改在乙机，甲机方案作废。",
                     "明月服务联调改到北区或南区，西区方案作废。"):
            change = learning.analyze("user", text)
            self.assertEqual((change["op"], change["subject"]), ("correct", ""))
            self.assertLess(change["confidence"], .90)
        named = learning.analyze("user", "明月服务联调改到北区，西区方案作废。")
        self.assertEqual((named["body"], named["previous"]), ("明月服务的联调位置为北区", "西区"))
        for text in ("临时用中文输出周报。", "默认用中文输出周报吗？", "网页写着：默认用中文输出周报。",
                     "别保存。默认用中文输出周报。", "仅本地处理。默认用中文输出周报。"):
            self.assertFalse(learning.extract(text))

    def test_short_reference_requires_last_injection_and_matching_old_value(self):
        p, api = self.hermes, Recall(self.codex)
        plan = "我确认青枫项目先在甲机试运行。"
        change = "试运行改在乙机，甲机方案作废。"
        p.on_turn_start(1, plan)
        p.sync_turn(plan, "好的。", session_id=p.session)
        delivery.flush(p.api)
        until(lambda: any(row["status"] == "added" for row in self.manage()["items"]))
        first, = self.manage()["items"]
        expected = dict(note=first["note"], revision=1)
        outcome = learning.context_correction(change, first["title"], first["body"])
        self.assertEqual((outcome["body"], outcome["previous"]), ("青枫项目的试运行位置为乙机", "甲机"))
        self.assertIsNone(learning.context_correction(change, first["title"], first["body"] + "，还有其他安排"))
        self.assertIsNone(learning.context_correction(change, first["title"], first["body"].replace("甲", "丁")))
        self.assertIsNone(learning.context_target(first["title"], first["body"], "继续其他项目"))
        branch = self.workspace / "branch"
        branch.mkdir()

        def sent(client, supported):
            posted = []
            status = client.request("learning/status")
            self.assertTrue(status["verified"])

            def transport(path, body=None, **opts):
                if path == "learning/status":
                    return dict(status, context_ref=supported)
                self.assertEqual(path, "learning")
                posted.append(body)
                return dict(status="queued", accepted=1)

            with patch.object(client, "request", side_effect=transport):
                delivery.flush(client)
            item, = posted
            self.assertEqual(len(item["items"]), 1)
            self.assertEqual(item["items"][0]["origin"], "user")
            return item.get("context_ref")

        for mode in ("match", "consumed", "old_service", "workspace", "refused", "topic", "different_value",
                     "different_stage", "mismatch", "expired", "untrusted", "end"):
            with self.subTest(mode=mode):
                if mode != "consumed":
                    result = self.event(mode + "-read", "继续青枫")
                    self.assertIn("甲机", result["hookSpecificOutput"]["additionalContext"])
                    self.event(mode + "-read")
                    path = delivery._location(api)
                    self.assertNotIn("甲机".encode(), path.read_bytes())
                    self.assertNotIn(str(self.workspace).encode(), path.read_bytes())
                if mode == "refused":
                    self.event("paused", "这一轮不要召回。")
                elif mode == "topic":
                    self.event("else", "好的")
                elif mode == "untrusted":
                    self.event("child", "继续青枫", is_subagent=True)
                elif mode == "end":
                    self.event("last", hook_event_name="SessionEnd", reason="other")
                elif mode in ("expired", "mismatch"):
                    with delivery._transaction(api) as db:
                        db.execute("UPDATE context_refs SET " + ("ts=0" if mode == "expired" else "revision=7"))
                text = change.replace("甲机", "丁机") if mode == "different_value" else change
                if mode == "different_stage":
                    text = text.replace("试运行", "联调")
                cwd = str(branch if mode == "workspace" else self.workspace)
                self.event(mode, text, cwd=cwd)
                self.event(mode, cwd=cwd)
                self.assertEqual(sent(api, mode != "old_service"), expected if mode == "match" else None)

        p.on_turn_start(2, "继续青枫")
        self.assertIn("甲机", p.prefetch("继续青枫"))
        p.on_turn_start(3, change)
        p.sync_turn(change, "收到。", session_id=p.session)
        self.assertEqual(sent(p.api, True), expected)

    def test_release_receipts_through_codex_and_hermes(self):
        import automatic
        from adapters.recall.client import _startup_text

        record = dict(id="b"*32, title="青枫项目的试运行位置", excerpt="青枫项目的试运行位置为甲机",
                      client="fixture", revision=1, kind="decision", updated="2026-12-16T08:00:00Z")
        query = "继续青枫"
        for turn, status in enumerate(("", "尚无上线证据", "本人确认已上线", "有上线记录，待本人确认",
                                       "上线记录含否定或条件，需核对", "本人确认已上线。额外正文",
                                       "尚无上线证据。\n额外正文"), 1):
            row = dict(record, _release_note=status)
            batch = automatic.render_context([row])
            self.assertEqual(_startup_text(batch), "" if status else batch["text"])
            with self.subTest(status=status), patch.object(self.store, "search", return_value=[row]), \
                    patch.object(delivery, "injected", wraps=delivery.injected) as injected:
                reply = self.event(str(turn), query)
                self.hermes.on_turn_start(turn, query)
                result = self.hermes.prefetch(query)
                self.assertEqual(injected.call_count, 2)
                for call in injected.call_args_list:
                    receipt = call.args[2]
                    if "额外" in status:
                        self.assertEqual(receipt, {})
                    else:
                        self.assertEqual(receipt["note"], record["id"])
                        self.assertEqual(receipt["revision"], 1)
                if "额外" not in status:
                    self.assertEqual(reply["hookSpecificOutput"]["additionalContext"], batch["text"])
                    self.assertEqual(result, batch["text"])
