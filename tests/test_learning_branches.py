"""Synthetic paired desktop captures, no user worktree or model calls."""

import time
from unittest import TestCase

import learn_store as records
import learn_worker
import managed_evidence
import memory_events
import project_evidence
import test_learning_store as fixture


ADD = "我确认青枫项目先在甲机试运行。"
CHANGE = "青枫项目试运行改在乙机，甲机方案作废。"
OMITTED = "试运行改在乙机，甲机方案作废。"
FORGET = "废弃青枫项目的试运行位置。"
PREFERENCE = "默认用中文输出周报。"
SLOT = "青枫项目的试运行位置"


class LearningBranches(TestCase):
    who = ("test", "a")
    proof = "e" * 64
    for method in ("key", "change", "overview", "setup_mode", "bind", "enable", "payload"):
        locals()[method] = getattr(fixture.LearningTests, method)

    def setUp(self):
        fixture.LearningTests.setUp(self)
        self.enable()
        with self.store.db(True) as db:
            records.pin(db, self.who, self.codex["id"], self.proof)

    def take(self, snippet, branch=None, **kw):
        delivery = self.payload(snippet, branch=branch, **kw)
        result = records.enqueue(self.queue, self.codex, delivery, self.proof)
        if result["status"] != "queued":
            return result
        self.assertTrue(learn_worker.batch(self.queue, False))
        return self.overview()["items"][0]

    def test_only_paired_hosts_and_supported_stages(self):
        self.assertTrue(records.status(self.store, self.codex, self.proof)["branch"])
        self.assertNotIn("branch", records.status(self.store, self.codex, None))
        self.assertNotIn("branch", records.status(self.store, self.hermes, None))
        other = self.key("Codex")
        self.bind(other)
        for actor, proof in ((self.codex, None), (self.codex, "c"*64), (other, None)):
            self.assertEqual(records.enqueue(self.queue, actor, self.payload(ADD, branch="dev/A"), proof)["accepted"], 0)
        with self.store.db(True) as db:
            records.pin(db, self.who, self.hermes["id"], self.proof)
        for branch in ("../a", "/tmp/b", "dev/.hidden", "dev/a b", "HEAD", "dev/" + "a"*40,
                       "very/" + "suffix/"*13 + "z"):
            self.assertEqual(self.take(ADD, branch)["accepted"], 0)
        self.assertEqual(self.take("我确认青枫项目在 dev/a 分支测试通过。", "dev/A")["accepted"], 0)
        self.assertEqual(self.take("我确认青枫项目测试通过 · 分支 dev/A。")["accepted"], 0)
        self.assertEqual(self.overview()["total"], 0)
        self.take("", "dev/A", items=[dict(origin="user", snippet=s) for s in (ADD, PREFERENCE)])
        pref, stage = self.overview()["items"]
        self.assertEqual(pref["title"], "周报的默认语言")
        self.assertEqual(stage["title"], SLOT + " · 分支 dev/A")
        self.assertEqual(self.take(PREFERENCE, "dev/a")["status"], "ignored")
        self.bind(self.codex, False)
        self.assertNotIn("branch", records.status(self.store, self.codex, self.proof))

    def test_paired_hermes_narrows_stage_and_preserves_case(self):
        with self.store.db(True) as db:
            records.pin(db, self.who, self.hermes["id"], self.proof)
        self.assertTrue(records.status(self.store, self.hermes, self.proof)["branch"])
        delivery = self.payload(ADD, self.hermes, branch="dev/A")
        self.assertEqual(records.enqueue(self.queue, self.hermes, delivery, None)["accepted"], 0)
        self.assertEqual(records.enqueue(self.queue, self.hermes, delivery, self.proof)["accepted"], 1)
        self.assertTrue(learn_worker.batch(self.queue, False))
        row, = self.overview()["items"]
        self.assertEqual(row["title"], SLOT + " · 分支 dev/A")
        self.assertEqual(self.take(ADD, "dev/A")["status"], "ignored")
        self.assertNotEqual(self.take(ADD, "dev/a")["note"], row["note"])

    def test_identical_branches_update_retire_restore_undo(self):
        a, b, base = [self.take(ADD, branch) for branch in ("dev/A", "dev/a", None)]
        self.assertEqual([r["status"] for r in (a, b, base)], ["added"] * 3)
        self.assertEqual(len({r["note"] for r in (a, b, base)}), 3)
        self.assertEqual({r["body"] for r in (a, b, base)}, {SLOT + "为甲机"})
        self.assertEqual({r["evidence"] for r in (a, b, base)}, {ADD})
        self.assertEqual([project_evidence.branch_of(r) for r in (a, b, base)], ["dev/A", "dev/a", ""])
        with self.store.db() as db:
            self.assertEqual({r[0] for r in db.execute("SELECT subject FROM learn_events")}, {SLOT})
            self.assertEqual(db.execute("SELECT count(DISTINCT fingerprint) FROM learn_events").fetchone()[0], 3)
        self.assertEqual(self.take(ADD, "dev/a")["status"], "ignored")
        updated = self.take(CHANGE, "dev/A")
        self.assertEqual((updated["status"], updated["note"]), ("updated", a["note"]))
        self.assertEqual(updated["title"], SLOT + " · 分支 dev/A")
        self.assertEqual(updated["body"], SLOT + "为乙机")
        self.assertEqual(updated["evidence"], CHANGE)
        self.change("undo", ids=[updated["id"]])
        self.assertEqual(self.store.read(self.codex, a["note"])["body"], SLOT + "为甲机")
        self.change("restore", ids=[updated["id"]])
        retired = self.take(FORGET, "dev/A")
        self.assertEqual((retired["status"], retired["note"]), ("retired", a["note"]))
        self.assertEqual(self.take(ADD, "dev/A")["status"], "ignored")
        self.change("restore_version", ids=[a["id"]], current_revision=retired["revision"])
        self.assertEqual(self.store.read(self.codex, a["note"])["body"], a["body"])
        for row in (b, base):
            self.assertEqual(self.store.read(self.codex, row["note"])["revision"], 1)
        self.assertEqual(self.take(CHANGE)["note"], base["note"])
        self.assertEqual(self.take(FORGET, "dev/a")["note"], b["note"])

    def test_late_replay_and_pending_approval(self):
        now = int(time.time())
        pending = self.take(CHANGE, "dev/A", occurred_at=now + 2)
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(self.take(ADD, "dev/A", occurred_at=now)["status"], "ignored")
        unrelated = self.take(ADD, "dev/a", occurred_at=now)
        self.assertEqual(unrelated["status"], "added")
        self.change("approve", ids=[pending["id"]])
        self.assertEqual(self.store.read(self.codex, unrelated["note"])["revision"], 1)

    def test_text_cannot_supply_a_checkout(self):
        event = self.take("我确认青枫项目的分支 dev/A 已测试通过。")
        self.assertEqual((event["status"], event["can_approve"]), ("pending", False))
        event = self.take("我确认青枫项目的分支 dev/A 已测试通过。", "dev/A")
        self.assertEqual(event["status"], "added")

    def test_reference_cannot_cross_a_checkout(self):
        a, b = [self.take(ADD, branch) for branch in ("dev/A", "dev/a")]

        def offer():
            context = dict(id=a["note"], title=a["title"], content=a["body"], revision=1, kind="decision")
            with self.store.db(True) as db:
                records.offer_context(db, self.who, self.codex["id"], "继续青枫项目", [context])
            return dict(note=a["note"], revision=1)

        for branch in ("dev/a", None):
            refused = self.take(OMITTED, branch, context_ref=offer())
            self.assertEqual((refused["status"], refused["note"], refused["can_approve"]),
                             ("pending", "", False))
        self.assertEqual(self.take(OMITTED, "dev/a", context_ref=offer())["status"], "ignored")
        accepted = self.take(OMITTED, "dev/A", context_ref=offer())
        self.assertEqual((accepted["status"], accepted["note"]), ("updated", a["note"]))
        self.assertEqual(accepted["evidence"], OMITTED)
        self.assertEqual(accepted["title"], a["title"])
        self.assertEqual(self.store.read(self.codex, b["note"])["revision"], 1)

    def test_managed_neighbors_do_not_link_parallel_decisions(self):
        rows = [self.take(ADD, branch) for branch in ("dev/A", "dev/a", None)]
        with self.store.db() as db:
            for row in rows:
                event = memory_events.lookup(db, self.who, row["note"], 1)
                note = managed_evidence.source(db, self.who, event, {})
                rule, pair = managed_evidence.neighbor(db, self.store, self.who, note, {})
                self.assertEqual((rule, len(pair)), ("", 1))
        # Isolation must not hide a real duplicate on the same branch.
        row = rows[0]
        peer = self.store.save(self.admin, dict(title=row["title"], body=row["body"], kind="decision"))
        with self.store.db() as db:
            event = memory_events.lookup(db, self.who, row["note"], 1)
            note = managed_evidence.source(db, self.who, event, {})
            rule, pair = managed_evidence.neighbor(db, self.store, self.who, note, {})
            self.assertEqual(rule, "duplicate")
            self.assertEqual({n["id"] for n in pair}, {row["note"], peer["id"]})


class BranchLoopback(TestCase):
    def test_git_to_current_revision_after_session_end(self):
        """Real loopback adapter and service, temporary HEAD files and synthetic speakers only."""
        from adapters import Recall
        from adapters.recall import delivery
        from test_bridge_v2 import LearningPair, until

        lab = LearningPair()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        git = lab.workspace / ".git"
        for name in ("objects", "refs"):
            (git / name).mkdir(parents=True)

        def select(branch):
            (git / "HEAD").write_text("ref: refs/heads/" + branch + "\n")

        def complete(turn, text, count):
            lab.event(turn, text)
            lab.event(turn)
            lab.event(turn, hook_event_name="SessionEnd", reason="other")
            delivery.flush(Recall(lab.codex))
            until(lambda: len(lab.manage()["items"]) == count and
                  lab.manage()["items"][0]["status"] not in ("queued", "running"))
            return lab.manage()["items"][0]

        select("dev/A")
        first = complete("first", ADD, 1)
        select("dev/a")
        second = complete("second", ADD, 2)
        self.assertEqual([first["status"], second["status"]], ["added", "added"])
        self.assertNotEqual(first["note"], second["note"])
        select("dev/A")
        seen = lab.event("read", "继续青枫")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("甲机", seen)
        self.assertNotIn("dev/a", seen)
        lab.event("read")
        update = complete("change", OMITTED, 3)
        self.assertEqual((update["status"], update["note"], update["revision"]), ("updated", first["note"], 2))
        self.assertEqual(update["evidence"], OMITTED)
        current = lab.event("updated", "继续青枫")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("乙机", current)
        self.assertNotIn("甲机", current)
        lab.event("updated")
        select("dev/a")
        peer = lab.event("peer", "继续青枫")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("甲机", peer)
        self.assertNotIn("乙机", peer)
        lab.inference.assert_not_called()
