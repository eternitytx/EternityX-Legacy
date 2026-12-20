"""Only synthetic daily batches. Build the wire representation without sending it."""
from copy import deepcopy
import json
import unittest

import agent_models
from daily_prompt import message, validate


DAY = "2026-12-17"
KINDS = ("theme", "project", "progress", "cross", "evolution", "supplement", "duplicate", "conflict")


def row(title, *parts, lifecycle="current", masked=False, **extra):
    return dict(title=title, paragraphs=list(parts), lifecycle=lifecycle, masked=masked, **extra)


class DailyPrompt(unittest.TestCase):
    def setUp(self):
        self.rows = [
            row("  青枫测试  ", '首段有引号 " 和换行\n', " 已测试，尚未上线。 ", lifecycle="history",
                id="hidden-a", owner="hidden-owner", revision=90, event={"raw": "hidden-event"}),
            row("实施记录", "按计划准备验收。", masked=True, lifecycle="core", branch="hidden-branch"),
            row("原始资料", "〔位置〕", "原方案已经废弃。", masked=True, lifecycle="expired"),
        ]
        self.pair = dict(kind="progress", left=1, a=2, right=2, b=1)

    def test_exact_whitelist_fixed_prompt_strict_astra_schema_and_fingerprint(self):
        before = deepcopy(self.rows)
        msg = message(self.rows, DAY)
        self.assertEqual(set(msg), {"system", "text", "brain_schema", "fingerprint"})
        self.assertEqual(self.rows, before)
        wire = agent_models.payload("astra", "fixture", msg)
        self.assertFalse(wire["store"])
        self.assertFalse(wire["tools"])
        self.assertNotIn("hidden-", str(msg))
        self.assertNotIn("青枫测试", msg["system"] + str(msg["brain_schema"]))
        data = json.loads(wire["input"][1]["content"])
        expected = {str(i): {k: r[k] for k in ("title", "paragraphs", "lifecycle", "masked")}
                    for i, r in enumerate(self.rows, 1)}
        self.assertEqual(data, dict(day=DAY, overview=False, rows=expected))
        fmt = wire["text"]["format"]
        self.assertEqual((fmt["type"], fmt["strict"]), ("json_schema", True))
        schema = fmt["schema"]
        pairs = schema["properties"]["pairs"]
        self.assertEqual((schema["required"], pairs["type"], pairs["maxItems"]), (["pairs"], "array", 12))
        for obj in (schema, pairs["items"]):
            self.assertFalse(obj["additionalProperties"])
            self.assertEqual(set(obj["required"]), set(obj["properties"]))
        fields = pairs["items"]["properties"]
        self.assertEqual(set(fields), set(self.pair))
        self.assertEqual(fields["kind"]["enum"], list(KINDS))
        for key in ("a", "b", "left", "right"):
            self.assertEqual(fields[key], dict(type="integer", minimum=1, maximum=2 if key in ("a","b") else 3))
        self.rows[0].update(raw="hidden-detail", id="hidden-b")
        self.assertEqual(message(self.rows, DAY), msg)
        for batch, day in ((self.rows[::-1], DAY), (self.rows, "2026-12-18"),
                           ([self.rows[0] | dict(masked=True), *self.rows[1:]], DAY)):
            changed = message(batch, day)
            self.assertEqual(changed["system"], msg["system"])
            self.assertNotEqual(changed["fingerprint"], msg["fingerprint"])

    def test_independent_citations_reject_bad_references_without_replaying_batch(self):
        pairs = [self.pair | dict(b=2), self.pair, self.pair | dict(left=2, right=1, a=1)]
        self.assertEqual(validate(dict(pairs=pairs), self.rows, independent=True), [self.pair])
        with self.assertRaises(ValueError):
            validate(dict(pairs=pairs+[self.pair | dict(raw="forbidden")]), self.rows, independent=True)

    def test_full_rows_and_large_overview_are_not_truncated_or_filtered(self):
        full = [row("API:\n设计", "SDK:\n", "版本说明。"*32, "  结尾的原段。\n") for _ in range(48)]
        raw = json.loads(message(full, DAY)["text"])["rows"]
        self.assertEqual(list(raw.values()), full)
        with self.assertRaises(ValueError):
            message(full, DAY, overview=True)
        rows = [row(f"合成条目 {i}", f"第 {i} 份任务说明。") for i in range(1, 534)]
        msg = message(rows, DAY, overview=True)
        self.assertNotEqual(msg["fingerprint"], message(rows, DAY)["fingerprint"])
        data = json.loads(msg["text"])
        self.assertTrue(data["overview"])
        self.assertEqual(list(data["rows"].values()), rows)
        props = msg["brain_schema"]["properties"]["pairs"]["items"]["properties"]
        self.assertEqual((props["left"]["maximum"], props["b"]["maximum"]), (533, 1))
        pair = dict(kind="theme", left=533, right=2, a=1, b=1)
        self.assertEqual(validate(dict(pairs=[pair]), rows), [pair])
        with self.assertRaises(ValueError):
            validate(dict(pairs=[pair | dict(a=2)]), rows)

    def test_no_keyword_gate_or_inferred_chronology_and_limit(self):
        rows = [row("匿名记录", text) for text in ("分组取样。", "层级抽查。")]
        self.assertEqual(validate(dict(pairs=[]), rows), [])
        self.assertEqual(validate(dict(pairs=[]), rows[:1]), [])
        for kind in KINDS:
            pair = dict(kind=kind, left=2, a=1, right=1, b=1)
            self.assertEqual(validate(dict(pairs=[pair]), rows), [pair])
        rows = [row("记录", f"样本 {i}。") for i in range(14)]
        pairs = [dict(kind="theme", left=1, a=1, right=i, b=1) for i in range(2, 15)]
        self.assertEqual(validate(dict(pairs=pairs[:12]), rows), pairs[:12])
        with self.assertRaises(ValueError):
            validate(dict(pairs=pairs), rows)

    def test_invalid_or_repeated_pair_rejects_the_entire_result(self):
        for patch in (dict(kind="write"), dict(kind="自由文本"), dict(kind=[]), dict(kind=True),
                      dict(a=3), dict(a=0), dict(a=True), dict(b=2), dict(b="1"), dict(b=-1), dict(a=1.0),
                      dict(left=0), dict(left=4), dict(left=True), dict(right=1), dict(right=2.0),
                      dict(right=3, b=1), dict(quote="原文"), dict(reason="自由解释")):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                validate(dict(pairs=[self.pair | patch]), self.rows)
        for item in (None, [], {}, dict(pairs={}), dict(pairs=()), dict(pairs=[self.pair, {}]),
                     dict(pairs=[], extra="原文"), dict(pairs=[self.pair, self.pair]),
                     dict(pairs=[self.pair, dict(kind="cross", left=2, a=1, right=1, b=1)])):
            with self.subTest(item=item), self.assertRaises(ValueError):
                validate(item, self.rows)
        self.rows[0]["paragraphs"][1] = " \n"
        with self.assertRaises(ValueError):
            validate(dict(pairs=[self.pair]), self.rows)

    def test_bad_or_sensitive_source_fails_both_checks_without_echo(self):
        for change in (dict(masked=1), dict(lifecycle="unknown"), dict(title=[]), dict(paragraphs="x"),
                       dict(paragraphs=[]), dict(paragraphs=[1]),
                       dict(title="仅限本人，合成限制内容"), dict(paragraphs=["合成限制内容仅限本地。"]),
                       dict(paragraphs=["合成限制内容", "禁止外", "发。"]),
                       dict(paragraphs=["〔位置〕", "合成限制内容 https://example.invalid/path"])):
            rows = [*self.rows[:2], self.rows[2] | change]
            for action in (lambda: message(rows, DAY), lambda: validate(dict(pairs=[self.pair]), rows)):
                with self.subTest(change=change), self.assertRaises(ValueError) as error:
                    action()
                self.assertNotIn("合成限制内容", str(error.exception))
        for day in (None, 20261217, "20261217", "2026-02-29", "2026-12-17\n合成限制内容"):
            with self.assertRaises(ValueError) as error:
                message(self.rows, day)
            self.assertNotIn("合成限制内容", str(error.exception))
        for rows in ([], {}, [None], [dict(title="缺少字段")]):
            with self.assertRaises(ValueError):
                message(rows, DAY)
        with self.assertRaises(ValueError):
            message(self.rows, DAY, overview=1)
