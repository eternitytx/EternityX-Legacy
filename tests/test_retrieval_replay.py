"""Private synthetic stores, real ranking and evidence checks, no online model."""
import sqlite3
from unittest import TestCase
from unittest.mock import patch

import numpy as np

import memory
import retrieval_replay as replay
import test_daily_full as fixtures


STANDARD = dict(weight=1., flash="standard")


class Replay(TestCase):
    def setUp(self):
        self.lab = fixtures.DailyReading()
        self.addCleanup(self.lab.doCleanups)
        self.lab.setUp()
        self.lab.mode("managed")
        self.lab.enable()
        self.store, self.who = self.lab.store, self.lab.who
        self.store._catalog_queue = self.lab.queue

    def seed(self, label, title, body, **opts):
        # Stable synthetic ids keep both folds and all question styles deterministic.
        with patch.object(memory, "new_id", return_value=memory.digest(label)[:32]):
            note = self.lab.save(title, body, self.lab.admin, **opts)
        return note["id"], note["revision"]

    def test_scope_folds_and_preference_never_mix(self):
        ids = set()
        for x in "甲乙丙丁戊己庚辛壬癸寅卯辰巳午未申酉戌亥子丑":
            ids.add(self.seed(x, x+"枫项目的试运行位置", x+"枫项目在"+x+"号机试运行。"))
        duplicate = self.seed("other", "甲枫项目的安装规范", "甲枫项目安装前核对资料。")
        locked = self.seed("locked", "蓝鹿内部规范", "蓝鹿规范限管理员查阅。")
        self.seed("archived", "过去的准备流程", "只保留旧版。", status="archived")
        self.seed("off", "赤羽项目的协议", "赤羽项目采用外部协议。")
        self.seed("branch", "黄鹤构建流程", "仅适用于分支 feature/test。")
        self.seed("private", "数码照片整理", "只在本地保留相册资料。")
        self.lab.save("别人提示", "不属于本人的条目。", self.lab.other)
        with self.store.db(True) as db:
            db.execute("INSERT INTO agent_private VALUES(?,?,?)", (*self.who, locked[0]))
            db.execute("INSERT INTO project_briefs(project,owner,topic,provider,binding,state,updated)"
                       " VALUES(?,?,'赤羽','astra','none','off',?)", (*self.who, memory.stamp()))
        with self.store.db() as db:
            db.execute("BEGIN")
            train, blind = replay.build(db, self.store, self.who)
            self.assertGreaterEqual(min(len(train), len(blind)), 6)
            self.assertTrue({s.group for s in train}.isdisjoint(s.group for s in blind))
            self.assertEqual(len(train + blind), len(ids))
            self.assertTrue({s.ref for s in train + blind} <= ids | {duplicate})
            self.assertTrue(any(len(s.cues) == 2 for s in train + blind))
            self.assertTrue(any("那次" in s.query for s in train + blind))
            self.assertNotIn("试运行", repr(train + blind))
            fresh = replay.build(db, self.store, self.who, exclude={blind[0].group},
                                 seen={train[0].ref}, prefer=[blind[-1].ref[0]])
            self.assertEqual((fresh[0][-1], fresh[1][0]), (train[0], blind[-1]))
            self.assertNotIn(blind[0], fresh[1])
            self.assertEqual(set(fresh[0]), set(train))
            denied = replay.evaluate(db, self.store, self.who, [train[0], blind[0]],
                                     STANDARD, {"base": STANDARD})
            self.assertEqual(denied["base"]["unsafe"], 2)
            self.assertEqual(replay.build(db, self.store, ("lab", "b")), ([], []))
            self.assertFalse(replay.live(db, self.store, self.who, [locked]))
        self.lab.call.assert_not_called()

    def test_real_rank_order_improvement_and_regression(self):
        first, second = "南风周报规范", "盐谷项目的周报模板"

        def encode(text):
            # The second heading's term advantage is smaller than the semantic
            # gap at weight 1 and larger at .75. No label is read by the ranker.
            strength = 1. if text.startswith("还记得") else .74 if text.startswith(first) else .58
            vector = np.zeros(12, dtype="<f4")
            vector[:2] = strength, np.sqrt(1. - strength**2)
            return vector

        self.store.encoder.encode = encode
        samples = [replay.Sample(self.seed(t, t, t+"采用模板甲。", kind="experience"),
                                 "0"+str(i), "还记得之前提过"+t+"吗？", (t,))
                   for i, t in enumerate((first, second))]
        reduced = dict(STANDARD, weight=.75)
        with self.store.db() as db:
            db.execute("BEGIN")
            results = replay.evaluate(db, self.store, self.who, samples, STANDARD,
                                      dict(reduced=reduced, same=STANDARD))
            win, same = results["reduced"], results["same"]
            self.assertEqual((win["before"], win["after"], win["regressions"], win["unsafe"]), (1, 2, 0, 0))
            self.assertEqual(same["before"], same["after"])
            loss = replay.evaluate(db, self.store, self.who, samples, reduced, dict(old=STANDARD))["old"]
            self.assertEqual((loss["before"], loss["after"], loss["regressions"]), (2, 1, 1))
            self.assertEqual(db.total_changes, 0)
            self.assertFalse(db.execute("SELECT 1 FROM calls").fetchone())
        self.lab.call.assert_not_called()

    def test_flash_boundary_and_metadata_only_revocation(self):
        labels = "甲乙丙丁戊己"

        def encode(text):
            vector = np.zeros(12, dtype="<f4")
            for i, name in enumerate(labels):
                if name+"枫" in text:
                    vector[i] = .35 if text.startswith("还记得") else 1.
                    break
            vector[-1] = np.sqrt(1. - vector @ vector)
            return vector

        self.store.encoder.encode = encode
        samples = []
        for i, x in enumerate(labels):
            name = x + "枫项目的试运行位置"
            ref = self.seed(name, name, x+"枫项目在"+x+"号机试运行。")
            samples.append(replay.Sample(ref, "0"+str(i), "还记得之前提过"+name+"吗？", (name,)))
        variants = {k: dict(STANDARD, flash=k) for k in ("compact", "anchor")}
        refs = [s.ref for s in samples]
        with self.store.db() as db:
            db.execute("BEGIN")
            result = replay.evaluate(db, self.store, self.who, samples, STANDARD, variants)
            for trial in result.values():
                self.assertEqual(trial, dict(n=6, before=0, after=6, regressions=0, saved_before=0,
                                             saved_after=6, unsafe=0))

            def guard(op, table, column, *args):
                if op == sqlite3.SQLITE_READ and column in ("title", "body", "v"):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            db.set_authorizer(guard)
            self.assertTrue(replay.live(db, self.store, self.who, refs))
            self.assertFalse(replay.live(db, self.store, self.who, [(refs[0][0], 2)]))
            self.assertFalse(replay.live(db, self.store, ("lab", "b"), refs))
        with self.store.db(True) as db:
            db.execute("INSERT INTO agent_private VALUES(?,?,?)", (*self.who, refs[0][0]))
            self.assertFalse(replay.live(db, self.store, self.who, refs))
            stale = replay.evaluate(db, self.store, self.who, samples, STANDARD, variants)
            self.assertTrue(all(row["unsafe"] for row in stale.values()))
        self.lab.call.assert_not_called()
