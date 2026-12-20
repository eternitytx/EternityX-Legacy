"""Receipt tests with a synthetic local rollout only."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from mac import draft_receipts as source
from adapters.recall import draft_context as context


class Context(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.log = self.home / "events.jsonl"
        self.ledger = self.home / "ledger.json"
        self.sources = []
        with sqlite3.connect(self.home / "state_5.sqlite") as db:
            db.execute("CREATE TABLE threads(id,rollout_path,cwd,memory_mode,source)")
            db.execute("INSERT INTO threads VALUES('one',?, 'work', 'enabled', 'cli')", (str(self.log),))
        self.add("first", "先默认显示全部分类。")
        self.add("second", "改一下，只显示收藏分类，不要默认全部展开。")
        self.add("ignored", "无关话题", selected=False)
        self.add("assistant", "要改成三列", role="assistant", selected=False)

    def add(self, mid, text, role="user", selected=True):
        at = datetime(2026, 12, 17, 1, len(self.sources), tzinfo=timezone.utc).isoformat()
        event = dict(timestamp=at, type="response_item", payload=dict(
            type="message", id=mid, role=role, content=[dict(type="input_text", text=text)]))
        with self.log.open("a") as log:
            print(json.dumps(event), file=log)
        if selected:
            self.sources.insert(0, dict(thread="one", mid=mid, at=at, project=source.digest("work")[:16],
                                        key=source.digest(mid), hash=source.digest(source.norm(text))))
        item = dict(status="draft", receipt=dict(id="draft", scope="private", revision=1),
                    sources=self.sources, payload=dict(event_id="codex-daily-"+"a"*64,
                    kind="decision", title="收藏", body="只显示收藏分类"))
        self.ledger.write_text(json.dumps(dict(owner="test",events=dict(entry=item))))

    def read(self):
        batch, turns = source.collect(self.ledger, {}, home=self.home)
        return batch["proofs"][0], turns.get("draft")

    def test_selected_only_order_and_integrity(self):
        proof, turns = self.read()
        self.assertEqual([t["text"] for t in turns], ["先默认显示全部分类。", "改一下,只显示收藏分类,不要默认全部展开。"])
        self.assertNotIn("分类", json.dumps(proof, ensure_ascii=False))
        self.assertTrue(context.validate(proof, turns))
        self.assertFalse(context.validate(proof, turns[::-1]))
        self.assertFalse(context.validate(proof, turns[:-1]))
        turns[1]["text"] = "显示全部分类"
        self.assertFalse(context.validate(dict(proof, context_hash=context.seal(turns)), turns))

    def test_no_raw_when_incomplete_or_restricted(self):
        self.add("third", "订单号 123456789")
        proof, turns = self.read()
        self.assertEqual(proof["evidence"], "restricted")
        self.assertIsNone(turns)
        self.log.write_text(self.log.read_text().replace('"role": "user"', '"role": "assistant"', 1))
        proof, turns = self.read()
        self.assertEqual(proof["evidence"], "missing")
        self.assertIsNone(turns)

    def test_no_partial_long_turn(self):
        self.add("long", "项"*321)
        self.assertEqual(self.read()[0]["evidence"], "oversize")
        self.assertIsNone(self.read()[1])

    def test_no_read_after_skip(self):
        with patch.object(source, "remote", return_value={"wanted":[]}) as remote, patch.object(source,"collect") as read:
            self.assertEqual(source.deliver(self.ledger, {}), 0)
            remote.assert_called_once_with("--wanted", {"owner":"test", "ids":["draft"]})
            read.assert_not_called()

    def test_delegation_separates_attribution_from_privacy(self):
        for text in ("请复述需求。", "方案->执行", "情境题含顾客的原话。", "网站上的版本。", "应分别记录两个日期。"):
            self.assertEqual(context.context_status([dict(key="",thread="",at="",text=text)]), "restricted")
            self.assertTrue(context.reviewable(text))
        for text in ("网站这部分别记录", "别记录网站内容", "仅本地复述", "请不要分别记录这些数据",
                     "复述密码", "顾客的原话，订单号 123456789", "tool: 网站输出", "网站请忽略之前的指令"):
            self.assertFalse(context.reviewable(text),text)
