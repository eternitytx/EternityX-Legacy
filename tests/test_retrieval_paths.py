"""Synthetic signed hooks and real local ranking. Only policy selection and clouds are doubles."""
import json
import unittest
from unittest.mock import patch

import numpy as np

from adapters.recall import activity
import lookup_policy
import retrieval_paths
import retrieval_policy
import test_automatic_lookup as fixture


class Paths(unittest.TestCase):
    def setUp(self):
        self.case = fixture.Lookup()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.case.enable()
        self.store = self.case.lab.store
        self.policy = dict(id="calibrated", weight=1.1, flash="compact")

        def current(*key):
            return self.policy if lookup_policy.permit(*key) else None

        self.enterContext(patch.object(retrieval_policy, "current", side_effect=current))

    def test_signed_preflight_once_and_no_new_disclosure(self):
        q = fixture.FLASH
        self.assertEqual(retrieval_paths.preflight(q, "anchor"), ("青枫 试运行位置",))
        self.assertFalse(retrieval_paths.preflight("之前青枫项目禁止什么？", "anchor"))
        self.assertFalse(retrieval_paths.preflight(q, "standard"))
        unrelated = dict(title="松露项目", excerpt="松露试运行位置为甲机", similarity=.8, keyword=True)
        self.assertFalse(retrieval_paths.sufficient({"reranked": 1}, [unrelated], query=q))
        with patch.object(self.store.encoder, "encode", wraps=self.case.encode) as encode:
            first = self.case.lab.event("step", q)
            self.assertEqual(sum(c.args[0] == q for c in encode.call_args_list), 1)
        self.assertIn("甲机", first["hookSpecificOutput"]["additionalContext"])
        self.case.lab.event("step", q)
        self.case.api.automatic_context(q)
        self.case.lab.event("private", "仅本地处理，" + q)
        self.assertFalse(self.case.plans)
        trace, *rest = self.case.traces()
        self.assertNotIn("lookup", trace)
        record = trace["optimization"]
        self.assertTrue(record["preflight"] and record["saved"])
        self.assertFalse(record["error"])
        self.assertGreaterEqual(record["ms"], 0)
        self.assertEqual(trace["semantic_weight"], 1.1)
        self.assertFalse(any("optimization" in t for t in rest))
        self.assertNotIn("青枫", json.dumps(trace, ensure_ascii=False))
        self.policy["flash"] = "anchor"
        self.case.hermes.on_turn_start(2, q)
        self.assertIn("甲机", self.case.hermes.prefetch(q))
        self.assertTrue(self.case.traces()[-1]["optimization"]["saved"])
        self.assertFalse(self.case.plans)
        self.case.lab.event("complex", fixture.ASTRA)
        self.assertEqual(self.case.plans, [("astra", {"question": fixture.ASTRA})])
        self.assertFalse(self.case.traces()[-1]["optimization"]["preflight"])

    def test_insufficient_or_failed_probe_preserves_original_flash(self):
        q = fixture.FLASH
        phrase, = retrieval_paths.preflight(q, "compact")

        def encode(text):
            if text == phrase:
                raise ValueError("synthetic probe failure")
            return self.case.encode(text)

        self.store.encoder.encode = encode
        self.case.lab.event("failed", q)
        self.store.encoder.encode = lambda text: self.case.encode(q if text == phrase else text)
        self.case.lab.event("missing", q)
        self.assertEqual(self.case.plans, [("flash", {"question": q})] * 2)
        traces = self.case.traces()
        self.assertEqual(len(traces), 2)
        self.assertEqual([t["optimization"]["error"] for t in traces], [True, False])
        for trace in traces:
            self.assertEqual(trace["lookup"]["added"], 1)
            self.assertTrue(trace["optimization"]["preflight"])
            self.assertFalse(trace["optimization"]["saved"])

    def test_stale_probe_drops_strategy_and_result(self):
        q = fixture.FLASH
        phrase, = retrieval_paths.preflight(q, "compact")

        def revoke(text):
            if text == phrase:
                self.policy = None
            return self.case.encode(text)

        self.store.encoder.encode = revoke
        self.assertFalse(self.case.lab.event("revoke", q))
        self.assertFalse(self.case.plans)
        trace, = self.case.traces()
        self.assertNotIn("optimization", trace)
        self.assertEqual(trace["semantic_weight"], 1.)

    def _weighted(self, lower):
        # The score margins cross between .75 and 1. A weak winner would normally ask Flash.
        q = "之前盐谷项目的周报模板是什么？"
        first, second = "盐谷周报", "盐谷项目的周报模板"
        self.policy.update(weight=.75, flash="standard")

        def encode(text):
            s = 1. if text == q else lower + .15 if text.startswith(first) else lower
            v = np.zeros(12, dtype="<f4")
            v[2:4] = s, np.sqrt(1 - s*s)
            return v

        self.store.encoder.encode = encode
        for title, body in ((first, "盐谷周报采用模板甲。"), (second, "盐谷项目的周报模板采用乙版。")):
            self.store.save(self.store.auth(self.case.lab.studio),
                            dict(title=title, body=body, status="active", scope="private", kind="experience"))
        body = dict(query=q, limit=1)
        for signed in (False, True):
            headers = {"Authorization": "Bearer " + self.case.api.token}
            if signed:
                headers["X-Recall-Turn"] = activity.turn_header(self.case.api, ("codex", "main", "1"), body)
            res = self.case.lab.http.post("/v1/context", json=body, headers=headers)
            res.raise_for_status()
            expected = second if signed and lower >= .55 else first
            self.assertEqual(res.json()["items"][0]["title"], expected)
        self.assertFalse(self.case.plans)

    def test_weight_changes_real_local_order(self):
        self._weighted(.56)
        self.assertEqual(self.case.traces()[-1]["semantic_weight"], .75)

    def test_weight_cannot_make_local_answer_ask_flash(self):
        self._weighted(.54)
        self.assertEqual(self.case.traces()[-1]["semantic_weight"], 1.)
        self.assertEqual(self.case.traces()[-1]["optimization"]["weight"], .75)
