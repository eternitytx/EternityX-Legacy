"""Synthetic SQLite budget accounting, including independent concurrent writers."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

import agent_ledger as ledger
from memory import Store
from test_store import Stub


OWNER = ("demo", "alice")
LIMITS = {"flash": {"calls": 3, "tokens": 100}, "astra": {"calls": 1, "tokens": 30}}
BEFORE = datetime(2026, 12, 15, 15, 59, 59, 999999, tzinfo=timezone.utc)
AFTER = datetime(2026, 12, 15, 16, tzinfo=timezone.utc)
USAGE = dict(input_tokens=12, output_tokens=8, total_tokens=20)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(ledger.SCHEMA)
        self.db.executescript(ledger.SCHEMA)

    def reserve(self, job="j1", tokens=80, provider="flash", who=OWNER, day=BEFORE):
        ledger.reserve(self.db, who, job, provider, "vendor/model-1.0", tokens, LIMITS, now=day)

    def stats(self, who=OWNER, day=BEFORE):
        return ledger.stats(self.db, who, LIMITS, now=day)

    def test_two_providers_and_call_limit(self):
        self.reserve(tokens=30, provider="astra")
        self.reserve()
        self.assertEqual(ledger.steps(self.db, OWNER, "j1"), [
            dict(provider=p, model="vendor/model-1.0", status="running", elapsed_ms=0, usage={})
            for p in ("astra", "flash")
        ])
        ledger.finish(self.db, OWNER, "j1", "astra", "invalid", USAGE, 44)
        with self.assertRaises(ledger.BudgetExceeded):
            self.reserve("j2", 1, "astra")
        self.assertEqual(self.stats()["astra"],
                         dict(calls=1, tokens=20, reserved=0, call_limit=1, token_limit=30))
        self.assertEqual(self.stats()["flash"],
                         dict(calls=1, tokens=0, reserved=80, call_limit=3, token_limit=100))
        self.assertEqual(ledger.steps(self.db, OWNER, "j1")[0],
                         dict(provider="astra", model="vendor/model-1.0", status="invalid",
                              usage=USAGE, elapsed_ms=44))

    def test_token_limit_and_duplicate_settlement(self):
        self.reserve()
        with self.assertRaises(ledger.BudgetExceeded):
            self.reserve("j2", 21)
        with self.assertRaises(ledger.BudgetExceeded):
            self.reserve("j1", 1)
        ledger.finish(self.db, OWNER, "j1", "flash", "ok", USAGE, 17)
        ledger.finish(self.db, OWNER, "j1", "flash", "error", {}, 0)
        self.reserve("j2", 80)
        with self.assertRaises(ledger.BudgetExceeded):
            self.reserve("j3", 1)
        self.assertEqual(self.stats()["flash"],
                         dict(calls=2, tokens=20, reserved=80, call_limit=3, token_limit=100))
        self.assertEqual(ledger.steps(self.db, OWNER, "j1")[0]["status"], "ok")

    def test_unknown_invalid_overrun_and_zero(self):
        for usage in ({}, {"total_tokens": 1}, dict(USAGE, input_tokens=True),
                      dict(USAGE, total_tokens=19), dict(USAGE, input_tokens=-1),
                      dict(USAGE, output_tokens=100, total_tokens=112)):
            with self.subTest(usage=usage):
                self.reserve()
                ledger.finish(self.db, OWNER, "j1", "flash", "error", usage, 1)
                self.assertEqual(self.stats()["flash"]["reserved"], 80)
                self.assertEqual(ledger.steps(self.db, OWNER, "j1")[0]["usage"], {})
                self.db.rollback()
        self.reserve()
        ledger.finish(self.db, OWNER, "j1", "flash", "ok", dict.fromkeys(USAGE, 0), 0)
        self.assertEqual(self.stats()["flash"]["reserved"], 0)
        self.reserve("j2", 100)

    def test_shanghai_midnight_and_duplicate_after_reset(self):
        self.reserve()
        self.assertEqual(self.stats(day=AFTER)["flash"]["calls"], 0)
        self.reserve("j2", 100, day=AFTER)
        ledger.finish(self.db, OWNER, "j1", "flash", "ok", USAGE, 3)
        self.assertEqual(self.stats()["flash"]["tokens"], 20)
        self.assertEqual(self.stats(day=AFTER)["flash"]["reserved"], 100)
        ledger.finish(self.db, OWNER, "j2", "flash", "ok", USAGE, 2)
        with self.assertRaises(ledger.BudgetExceeded):
            self.reserve("j1", 1, day=AFTER)
        with self.assertRaises(ValueError):
            self.stats(day=AFTER.replace(tzinfo=None))

    def test_owner_and_space_isolation(self):
        self.reserve()
        for who in (("demo", "bob"), ("other", "alice")):
            self.assertEqual(ledger.steps(self.db, who, "j1"), [])
            self.assertEqual(self.stats(who)["flash"]["calls"], 0)
            ledger.finish(self.db, who, "j1", "flash", "ok", USAGE, 1)
            self.reserve(tokens=100, who=who)
        self.assertEqual(self.stats()["flash"]["reserved"], 80)
        self.assertEqual(ledger.steps(self.db, OWNER, "j1")[0]["status"], "running")

    def test_recovery_and_caller_rollback(self):
        self.reserve()
        self.db.rollback()
        self.assertEqual(self.stats()["flash"]["calls"], 0)
        self.reserve()
        self.reserve("j2", 20)
        self.db.commit()
        ledger.finish(self.db, OWNER, "j1", "flash", "ok", USAGE, 4)
        ledger.recover(self.db)
        self.db.rollback()
        self.assertEqual(self.stats()["flash"]["reserved"], 100)
        ledger.finish(self.db, OWNER, "j1", "flash", "ok", USAGE, 4)
        ledger.recover(self.db)
        ledger.recover(self.db)
        ledger.finish(self.db, OWNER, "j2", "flash", "ok", USAGE, 3)
        self.assertEqual(ledger.steps(self.db, OWNER, "j1")[0]["status"], "ok")
        self.assertEqual(ledger.steps(self.db, OWNER, "j2")[0]["status"], "interrupted")
        self.assertEqual(self.stats()["flash"]["reserved"], 20)

    def test_reject_free_text_and_whitelist_counters(self):
        for model in ("model with body", "sk-" + "x" * 20, "https://example.invalid/?key=test"):
            with self.assertRaises(ValueError):
                ledger.reserve(self.db, OWNER, "j1", "flash", model, 1, LIMITS)
        with self.assertRaises(ValueError):
            self.reserve("job with private text")
        for value in (True, 0, -1, 1.1, 2**63):
            with self.assertRaises(ValueError):
                self.reserve(tokens=value)
        self.reserve()
        for status, elapsed in (("diagnostic-text", 1), ("ok", -1), ("error", True)):
            with self.assertRaises(ValueError):
                ledger.finish(self.db, OWNER, "j1", "flash", status, {}, elapsed)
        ledger.finish(self.db, OWNER, "j1", "flash", "error", dict(USAGE, raw="diagnostic-text"), 9)
        self.assertNotIn("diagnostic-text", " ".join(self.db.iterdump()))
        self.assertEqual(ledger.steps(self.db, OWNER, "j1")[0]["usage"], USAGE)

    def test_configured_daily_limits(self):
        limits = {"flash": {"calls": 60, "tokens": 240000}, "astra": {"calls": 8, "tokens": 64000}}
        for provider, limit in limits.items():
            for i in range(limit["calls"]):
                ledger.reserve(self.db, OWNER, f"job-{i}", provider, provider,
                               limit["tokens"] // limit["calls"], limits, now=BEFORE)
            with self.assertRaises(ledger.BudgetExceeded):
                ledger.reserve(self.db, OWNER, "extra", provider, provider, 1, limits, now=BEFORE)
            daily = ledger.stats(self.db, OWNER, limits, now=BEFORE)[provider]
            self.assertEqual(daily["calls"], limit["calls"])
            self.assertEqual(daily["reserved"] + daily["tokens"], limit["tokens"])

    def test_real_store_contention_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "data", Stub())
            with store.db() as db:
                db.executescript(ledger.SCHEMA)
            barrier = threading.Barrier(8, timeout=10)

            def submit(i):
                barrier.wait()
                try:
                    with store.db(True) as db:
                        ledger.reserve(db, OWNER, str(i), "flash", "flash", 100, LIMITS)
                except ledger.BudgetExceeded:
                    return None
                return str(i)

            with ThreadPoolExecutor(max_workers=8) as pool:
                winners = [job for job in pool.map(submit, range(8)) if job is not None]
            self.assertEqual(len(winners), 1)
            reopened = Store(Path(tmp) / "data", Stub())
            with reopened.db(True) as db:
                ledger.recover(db)
            with reopened.db() as db:
                self.assertEqual(ledger.steps(db, OWNER, winners[0])[0]["status"], "interrupted")
                self.assertEqual(db.execute("SELECT count(*) FROM agent_ledger").fetchone()[0], 1)
