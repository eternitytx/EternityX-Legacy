"""Daily selection → independent local check → new paired turns → automatic and owner rollback."""
from datetime import datetime
import json
import time
import unittest
from unittest.mock import patch

import numpy as np

import agent_ledger
import agent_models
import agent_policy
import astra_daily
import automation_policy
import daily_full
import retrieval_optimizer as optimizer
import retrieval_policy
import retrieval_replay
import snapshots
import test_automatic_lookup as hosts
from test_agent_pipeline import USAGE


CODES = "青甲乙丙丁戊己庚辛壬癸寅卯辰巳午未申酉戌亥子丑木火土金水春夏秋冬风雨雪云星日月川舟松竹"
WHO = ("lab", "a")


def vector(text):
    """Synthetic separable names. Conversational wrappers yield deliberately weak local matches."""
    v = np.zeros(len(CODES)+2, dtype="<f4")
    for i, code in enumerate(CODES):
        if code+"枫" in text:
            v[i] = .35 if "？" in text else 1.
            break
    v[-1] = np.sqrt(1. - v @ v)
    return v


class Optimization(unittest.TestCase):
    def setUp(self):
        self.case = hosts.Lookup()
        self.addCleanup(self.case.doCleanups)
        self.case.encode = vector
        self.case.setUp()
        self.queue = self.case.queue
        self.lab = self.case.lab
        self.store = self.lab.store
        self.admin = self.store.auth(self.lab.studio)
        self.case.enable()
        # Isolated future schedule: do not trigger the lab worker's wall-clock scan.
        self.at = int(datetime(2032, 1, 3, 3, 0, tzinfo=agent_ledger.SHANGHAI).timestamp())
        with self.store.db(True) as db:
            astra_daily.configure(db, WHO, self.queue, enabled=True, hour=3, now=self.at)
            daily_full.authorize(db, WHO, self.queue, now=self.at)
        self.change("optimization", enabled=True)
        self.assertTrue(self.info()["active"])
        self.decisions = []
        self.sender = self.enterContext(patch.object(agent_models, "complete", side_effect=self.model))

    def info(self):
        return self.case.post()["optimization"]

    def change(self, op, **fields):
        d = self.case.post()
        self.case.post(op, consent=True, generation=d["generation"], settings_version=d["settings_version"], **fields)

    def seed(self):
        for char in CODES[1:]:
            self.store.save(self.admin, dict(title=char+"枫项目的试运行位置",
                body=char+"枫项目在"+char+"号机试运行。", status="active", scope="private", kind="experience"))

    def model(self, provider, model, payload):
        if payload.get("interactive_lookup"):
            return self.case.model(provider, model, payload)
        self.assertEqual(provider, "astra")
        self.assertTrue(payload["retrieval_optimization"])
        self.assertNotIn("枫", json.dumps(payload, ensure_ascii=False))
        data = json.loads(payload["text"])
        self.assertEqual(set(data), {"current", "training", "feedback"})
        self.decisions.append(data)
        return agent_models.Reply(dict(choice="compact"), USAGE, agent_models.VERSIONS["astra"][-1])

    def tick(self, day=0):
        now = self.at+86400*day
        today = datetime.fromtimestamp(now, agent_ledger.SHANGHAI).date().isoformat()
        with self.store.db(True) as db:
            db.execute("INSERT INTO astra_daily_runs VALUES(?,?,?,?,?,0,0,0,0,0,0,0,'[]')",
                       (*WHO, today, automation_policy.generation(db, WHO), now))
        self.queue._optimization_check = 0
        self.assertTrue(optimizer.tick(self.queue, now=now))
        self.assertFalse(optimizer.tick(self.queue, now=now+600))
        return self.info()

    def winner(self):
        self.seed()
        info = self.tick()
        entry, = info["history"]
        self.assertEqual(entry["state"], "active", entry)
        self.assertEqual((info["policy"]["flash"], entry["choice"]), ("compact", "compact"))
        self.assertEqual(entry["tokens"], USAGE["total_tokens"])
        self.assertGreater(entry["report"]["saved_after"], entry["report"]["saved_before"])
        self.assertEqual(entry["report"]["unsafe"], 0)
        self.assertEqual(entry["report"]["regressions"], 0)
        return info["policy"]["id"]

    def test_new_paired_turns_see_winner_and_rollback_without_rescanning(self):
        uid = self.winner()
        time.sleep(.003)  # paired timestamps are in milliseconds
        text = self.lab.event("codex-a", hosts.FLASH)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("甲机", text)
        self.case.hermes.on_turn_start(1, hosts.FLASH)
        self.assertIn("甲机", self.case.hermes.prefetch(hosts.FLASH))
        self.assertFalse(self.case.plans)
        self.assertEqual(self.info()["usage"]["saved"], 2)
        self.assertEqual([r["optimization"]["id"] for r in self.case.traces()], [uid, uid])
        self.case.api.automatic_context(hosts.FLASH)
        self.assertNotIn("optimization", self.case.traces()[-1])
        with self.store.db() as db:
            self.assertIsNone(retrieval_policy.selected(db, ("lab", "b")))
        counts = snapshots.backup(self.store, self.store.root / "portable")["counts"]
        self.assertTrue(all(counts[k] == 0 for k in ("retrieval_consents","retrieval_groups","retrieval_experiments")))
        self.change("optimization_rollback", id=uid)
        self.assertEqual(self.info()["policy"]["id"], "")
        self.lab.event("codex-b", hosts.FLASH)
        self.assertEqual(self.case.plans, [("flash", {"question": hosts.FLASH})])
        self.assertNotIn("optimization", self.case.traces()[-1])
        self.assertEqual(self.info()["history"][0]["reason"], "manual")

    def test_revocation_of_one_revision_is_immediate_and_monitor_journals_it(self):
        self.winner()
        with self.store.db(True) as db:
            uid, rev = json.loads(retrieval_policy.selected(db, WHO)["refs"])[0]
            agent_policy.protect(db, WHO, agent_policy.Private(op="private", note=uid, revision=rev, enabled=True))
        self.assertFalse(self.info()["policy"]["id"])
        self.lab.event("no-policy", hosts.FLASH)
        self.assertNotIn("optimization", self.case.traces()[-1])
        self.queue._optimization_guard = 0
        optimizer.monitor(self.queue)
        record, = self.info()["history"]
        self.assertEqual((record["state"], record["reason"]), ("rolled_back", "evidence"))

    def test_reject_blind_regression_and_prevent_double_spend(self):
        self.seed()
        compare = retrieval_replay.evaluate
        calls = []

        def controlled(db, store, who, samples, baseline, variants):
            calls.append({s.group for s in samples})
            data = compare(db, store, who, samples, baseline, variants)
            if len(calls) == 2:
                self.assertEqual(len(self.decisions), 1)
                self.assertEqual(list(variants), ["compact"])
                data["compact"]["regressions"] += 1
            return data

        with patch.object(retrieval_replay, "evaluate", side_effect=controlled):
            r = self.tick()["history"][0]
        self.assertEqual((r["state"], r["reason"]), ("rejected", "regression"))
        self.assertTrue(calls[0].isdisjoint(calls[1]))
        self.assertFalse(self.info()["policy"]["id"])
        self.assertEqual(len(self.decisions), 1)

    def test_paused_while_model_decides_settles_without_publishing(self):
        self.seed()

        def pause(*args):
            self.change("daily_pause", paused=True)
            self.change("daily_pause", paused=False)
            return self.model(*args)

        self.sender.side_effect = pause
        r = self.tick()["history"][0]
        self.assertEqual((r["state"], r["tokens"]), ("stale", USAGE["total_tokens"]))
        self.assertFalse(self.info()["policy"]["id"])
        self.case.enable(False)
        self.case.enable(True)
        self.assertFalse(self.info()["enabled"])

    def test_small_sample_never_leaves_local_store(self):
        r = self.tick()["history"][0]
        self.assertEqual(r["state"], "insufficient")
        self.sender.assert_not_called()

    def test_worse_next_day_falls_back_without_another_dispatch(self):
        uid = self.winner()
        self.change("daily_pause", paused=True)
        self.assertFalse(self.info()["policy"]["id"])
        self.change("daily_pause", paused=False)
        self.assertEqual(self.info()["policy"]["id"], uid)
        compare = retrieval_replay.evaluate

        def weaker(db, store, who, samples, baseline, variants):
            self.assertEqual(list(variants), ["current"])
            result = compare(db, store, who, samples, baseline, variants)
            result["current"]["regressions"] = 1
            return result

        with patch.object(retrieval_replay, "evaluate", side_effect=weaker):
            overview = self.tick(1)
        self.assertEqual(overview["policy"]["id"], "")
        original = next(row for row in overview["history"] if row["id"] == uid)
        self.assertEqual((original["state"], original["reason"]), ("rolled_back", "regression"))
        self.assertEqual(len(self.decisions), 1)
        self.lab.event("rolled-back", hosts.FLASH)
        self.assertNotIn("optimization", self.case.traces()[-1])
