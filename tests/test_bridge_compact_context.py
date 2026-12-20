"""Synthetic automatic context across both host callbacks and checkout fallback."""
import json
from unittest import TestCase
from unittest.mock import patch

import test_bridge_branch as codex
import test_bridge_hermes_checkout as hermes
from adapters.recall.client import Recall, _START_NOTICE, _startup_text


def response(items, compact, suffix=""):
    separators = (",", ":") if compact else None
    body = json.dumps(items, ensure_ascii=False, separators=separators)
    return dict(text=_START_NOTICE.rstrip("\n") + suffix + "\n" + body, items=items)


class CompactContext(TestCase):
    def fixture(self, cls):
        lab = cls()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        return lab

    def setUp(self):
        self.desktop = self.fixture(codex.BranchBridge)
        self.query = "继续春水"
        self.preference = dict(self.desktop.preference, content='字段 "A: B",  保留空格。')
        self.items = [self.desktop.decision, self.preference]

    def test_both_hosts_keep_wire_style_and_only_preferences_on_uncertain_checkout(self):
        local = self.fixture(hermes.LocalCheckout)
        provider = local.provider()
        for turn, (uncertain, compact) in enumerate(((False, False), (False, True), (True, False), (True, True)), 1):
            if uncertain:
                for head in (self.desktop.head, local.head):
                    head.write_text("d"*40 + "\n")
            payload = response(self.items, compact)
            expected = response([self.preference], compact)["text"] if uncertain else payload["text"]
            with self.subTest(turn=turn), patch.object(Recall, "request", return_value=payload) as send:
                reply = self.desktop.event(str(turn), self.query)
                self.assertEqual(reply["hookSpecificOutput"]["additionalContext"], expected)
                provider.on_turn_start(turn, self.query)
                self.assertEqual(provider.prefetch(self.query), expected)
                self.assertEqual(send.call_count, 2)
                for call in send.call_args_list:
                    self.assertEqual(call.args[1].get("branch"), None if uncertain else "feature/A")

    def test_no_extra_prose_partial_validation_or_alternate_encodings(self):
        payload = response(self.items, True)
        bad = [dict(payload, text=payload["text"] + " "),
               dict(payload, text=payload["text"].replace('":', '": ', 1)),
               dict(payload, items=self.items[::-1]), dict(payload, extra=True),
               response(self.items, True, "尚无上线证据。附加正文"),
               response([dict(self.desktop.decision, extra=True), self.preference], True),
               response([dict(self.desktop.decision, revision=True), self.preference], True),
               response([self.preference, self.preference], True),
               response([dict(self.desktop.decision, title="甲"*1600), self.preference], True)]
        api = self.desktop.api
        for batch in bad:
            with patch.object(api, "request", return_value=batch):
                for branch in ("", None):
                    self.assertEqual(api.automatic_context(self.query, branch=branch), ("", 0))
        status = response(self.items, True, "尚无上线证据。")
        with patch.object(api, "request", return_value=status):
            self.assertEqual(api.automatic_context(self.query), (status["text"], 2))
            self.assertEqual(api.automatic_context(self.query, branch=None), ("", 0))

    def test_startup_and_receipt_remain_legacy_only(self):
        api = self.desktop.api
        for items in (self.items, self.items[:1]):
            tight = response(items, True)
            self.assertFalse(_startup_text(tight))
            self.assertFalse(_startup_text(tight, receipt=True))
            self.assertTrue(_startup_text(response(items, False)))
            with patch.object(api, "request", return_value=tight):
                receipt = {}
                api.automatic_context(self.query, receipt=receipt)
                self.assertEqual(receipt, {})
        with patch.object(api, "request", return_value=response([self.preference], True)):
            self.assertEqual(api.automatic_context(self.query, branch=None), ("", 0))
        with patch.object(api, "request", return_value=response(self.items[:1], False)):
            receipt = {}
            api.automatic_context(self.query, receipt=receipt)
            self.assertEqual(receipt["note"], self.desktop.decision["id"])
