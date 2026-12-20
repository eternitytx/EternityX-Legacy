"""Check the real auto context payload against each host's input boundary."""
import json
from unittest.mock import patch

import automatic
import test_bridge_branch as codex
import test_bridge_hermes_checkout as hermes
from adapters.recall.client import Recall, _startup_text
from test_retrieval_v2 import RetrievalFixture


class HostPacket(RetrievalFixture):
    def test_automatic_and_pinned_protocols_stay_distinct(self):
        desktop, gateway = codex.BranchBridge(), hermes.LocalCheckout()
        for host in desktop, gateway:
            self.addCleanup(host.doCleanups)
            host.setUp()
        provider = gateway.provider()
        for title, body, stage in (
            ("回归", "回归测试通过。", "tested"),
            ("阻塞", "阻塞原因是水位偏高。", "unknown"),
            ("下一步", "下一步复测水位。", "unknown"),
        ):
            self.milestone(title, body, stage, topic="春水", branch="feature/A")
        query = "继续春水"
        packet = self.store.context(self.codex, query, branch="feature/A")
        self.assertEqual(len(packet["items"]), 3)
        notice, contents = packet["text"].split("\n", 1)
        self.assertEqual(notice, automatic.NOTICE)
        self.assertEqual(contents, json.dumps(packet["items"], ensure_ascii=False, separators=(",", ":")))
        legacy = notice + "\n" + json.dumps(packet["items"], ensure_ascii=False)
        self.assertEqual(automatic.estimated_tokens(legacy) - self.call()["trace"]["estimated_tokens"], 41)
        self.assertEqual(_startup_text(packet), "")
        self.assertEqual(_startup_text(dict(packet, text=legacy)), legacy)
        with patch.object(Recall, "request", return_value=packet) as send:
            answer = desktop.event("protocol", query)
            self.assertEqual(answer["hookSpecificOutput"]["additionalContext"], packet["text"])
            provider.on_turn_start(1, query)
            self.assertEqual(provider.prefetch(query), packet["text"])
        self.assertEqual([r.args[1]["branch"] for r in send.call_args_list], ["feature/A"] * 2)
