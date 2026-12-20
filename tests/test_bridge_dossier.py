"""Synthetic JSONL/SDK contract tests. No real clients, transcripts or tokens."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from adapters import Recall
from adapters.bridge import handle, main
from adapters.recall.client import fingerprint
from connect import provision


class BridgeProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name) / "recall.json"
        self.config.write_text(
            json.dumps(
                {
                    "token": "fixture",
                    "url": "http://localhost:9999",
                    "capture": "explicit",
                    "offline_queue": True,
                }
            )
        )
        self.config.chmod(0o600)
        self.client = Recall(self.config)
        self.post = self.client.request = Mock(
            return_value={
                "id": "demo",
                "scope": "private",
                "status": "active",
                "revision": 1,
                "body": "omit",
            }
        )
        self.event = {
            "event": "project_event",
            "role": "user",
            "consent": True,
            "topic": "青枫",
            "title": "排期",
            "body": "通过隔离验收",
            "session_id": "private-session",
            "event_id": "private-turn",
            "stage": "tested",
            "branch": "feature/check",
            "evidence": "run-12 通过",
        }

    def test_retries_and_session_binding(self):
        self.assertEqual(
            handle(self.client, self.event),
            {"id": "demo", "scope": "private", "status": "active", "revision": 1},
        )
        endpoint, data = self.post.call_args.args
        self.assertEqual(endpoint, "memories")
        self.assertEqual(
            data["record"],
            {
                "topic": "青枫",
                "stage": "tested",
                "evidence": "run-12 通过",
                "branch": "feature/check",
                "certainty": "reported",
            },
        )
        self.assertEqual(data["scope"], "private")
        self.assertEqual(data["kind"], "event")
        self.assertEqual(data["session"], fingerprint(self.event["session_id"]))
        sent = json.dumps(data)
        for name in ("session_id", "event_id"):
            self.assertNotIn(self.event[name], sent)
        handle(self.client, self.event)
        self.assertEqual(self.post.call_args.args[1], data)
        handle(self.client, dict(self.event, evidence="run-13"))
        self.assertEqual(self.post.call_args.args[1]["event_id"], data["event_id"])
        handle(self.client, dict(self.event, session_id="other"))
        self.assertNotEqual(self.post.call_args.args[1]["event_id"], data["event_id"])

    def test_opt_in_and_author(self):
        ignored = {"status": "ignored"}
        for fields in (
            {"consent": False},
            {"consent": 1},
            {"is_bot": True},
            {"role": "assistant"},
            {"agent_id": "another"},
        ):
            self.assertEqual(handle(self.client, dict(self.event, **fields)), ignored)
        self.client.capture = "off"
        self.assertEqual(handle(self.client, self.event), ignored)
        self.client.capture = "drafts"
        self.client.author = "member"
        self.assertEqual(handle(self.client, self.event), ignored)
        self.assertEqual(handle(self.client, dict(self.event, author_id="other")), ignored)
        self.post.assert_not_called()
        self.assertEqual(handle(self.client, dict(self.event, author_id="member"))["id"], "demo")

    def test_invalid_metadata_does_not_reach_transport(self):
        for fields in (
            {"scope": "auto"},
            {"certainty": "confirmed"},
            {"messages": []},
            {"status": "active"},
            {"project": "foreign"},
            {"session_id": ""},
            {"event_id": " "},
            {"branch": "/Users/name/private"},
            {"stage": "typo"},
            {"evidence": ""},
            {"evidence": "密码：synthetic"},
            {"evidence": "demo.recallkey"},
            {"topic": "x" * 81},
            {"body": "user: hi assistant: hello"},
            {"body": "a\nb"},
        ):
            with self.subTest(fields=fields), self.assertRaises((ValueError, TypeError)):
                handle(self.client, dict(self.event, **fields))
        self.post.assert_not_called()

    def test_actor_gate_precedes_every_event(self):
        home = self.config.parent / "bridge"
        with self.assertRaises(ValueError):
            provision(home, self.config, "bridge", author_id="")
        provision(home, self.config, "bridge", author_id="member")
        bound = Recall(home / "recall.json")
        self.assertEqual(bound.author, "member")
        bound.request = self.post
        bound.flush = self.client.flush = Mock(side_effect=AssertionError)
        events = set(json.loads((home / "bridge.json").read_text())["events"])
        for event in events | {"search", "read", "consult"}:
            for api, fields in (
                (self.client, dict(author_id="unknown")), (self.client, dict(author_id=None)),
                (self.client, dict(turn_author=dict(id="unknown"))), (self.client, dict(is_group=True)),
                (self.client, dict(chat_type="private")), (self.client, dict(is_group=False)),
                (bound, {}), (bound, dict(author_id="other")), (bound, dict(author_id="member", is_group=True)),
            ):
                with self.subTest(event=event, actor=fields):
                    self.assertEqual(handle(api, dict(event=event, **fields)), {"status": "ignored"})
        self.post.assert_not_called()
        self.assertFalse(bound.cache.exists())
        self.assertFalse(self.client.cache.exists())
        self.post.return_value = {"text": "仅测试", "items": [{}]}
        self.assertEqual(handle(self.client, dict(event="before_turn", query="青枫验收")), {"context": "仅测试"})
        self.post.assert_called_once_with("context", {"query": "青枫验收", "limit": 4}, timeout=1.8)

    def test_evidence_never_queued(self):
        self.post.side_effect = OSError("offline")
        with self.assertRaises(OSError):
            handle(self.client, self.event)
        self.assertFalse(self.client.cache.exists())

    def test_read_and_protocol_discovery(self):
        folder = provision(self.config.parent / "bridge", self.config, "bridge")
        events = json.loads((folder / "bridge.json").read_text())["events"]
        self.assertTrue({"dossier", "project_event", "after_turn", "handoff"} <= set(events))
        self.client.capture = "off"
        query = {"event": "dossier", "role": "user", "consent": True}
        self.assertEqual(handle(self.client, dict(query, is_bot=True)), {"status": "ignored"})
        with self.assertRaises(ValueError):
            handle(self.client, dict(query, owner="other"))
        self.post.return_value = {"version": 1, "items": []}
        self.assertEqual(handle(self.client, query), self.post.return_value)
        self.post.assert_called_once_with("dossier")

    def test_jsonl_reject_and_continue(self):
        inp = [dict(self.event, transcript="sensitive"), self.event]
        stream = io.StringIO("\n".join(json.dumps(p) for p in inp))
        with (
            patch("sys.argv", ["bridge", "--config", str(self.config)]),
            patch("sys.stdin", stream),
            patch("sys.stdout", new_callable=io.StringIO) as out,
            patch("adapters.bridge.Recall", return_value=self.client),
        ):
            main()
        first, second = map(json.loads, out.getvalue().splitlines())
        self.assertEqual(first, {"error": "invalid_event"})
        self.assertEqual(second["id"], "demo")
        self.post.assert_called_once()
