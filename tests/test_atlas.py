"""Synthetic private notes only. Exercise caller-owned transactions and real Store revisions."""

from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

import atlas
import snapshots
from memory import Store
from test_store import Stub


class AtlasTests(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.root = Path(box.name)
        self.store = Store(self.root / "source", Stub())
        self.actor = self.auth("A", "demo")
        with self.store.db() as db:
            db.executescript(atlas.SCHEMA)
            db.executescript(atlas.SCHEMA)

    def auth(self, user, project):
        return self.store.auth(self.store.issue(user, project, "Studio", "studio", True))

    def save(self, title, body="已安排复核。结论仍待核对。", actor=None, old=None, **kw):
        if old:
            kw.update(id=old["id"], revision=old["revision"])
        return self.store.save(actor or self.actor, dict(title=title, body=body, **kw))

    def call(self, op, actor=None, **kw):
        with self.store.db(True) as db:
            return atlas.handle(db, actor or self.actor, dict(op="atlas." + op, **kw))

    def refresh(self):
        with self.store.db(True) as db:
            return atlas.refresh(db, self.actor)

    @staticmethod
    def path(tree, uid):
        nodes = {n["id"]: n for n in tree["nodes"]}
        node = next(i["node"] for i in tree["items"] if i["id"] == uid)
        path = []
        while node:
            path.append(nodes[node]["name"])
            node = nodes[node]["parent"]
        return path[::-1]

    def test_chinese_history_and_dossier(self):
        cases = [
            ("春节排班冲突检查", "排班", "fact"), ("夜班排班规则调整", "排班", "decision"),
            ("数据库备份恢复", "数据库", "fact"), ("数据库备份策略", "数据库", "event"),
            ("售后退款流程", "售后", "event"), ("售后退款条件", "售后", "preference"),
        ]
        expected = [(self.save(title, kind=kind)["id"], group) for title, group, kind in cases]
        meta = dict(topic="青枫", branch="feature/test", stage="tested", evidence="合成验收")
        note = self.save("排班冲突检查", record=meta)
        tree = self.call("preview")
        self.assertEqual(self.call("tree")["items"], [])
        for uid, group in expected:
            self.assertEqual(self.path(tree, uid)[0], group)
        self.assertEqual(self.path(tree, note["id"]), ["青枫", "feature/test", "排班", "冲突"])
        item = next(i for i in tree["items"] if i["id"] == note["id"])
        self.assertEqual((item["stage"], item["revision"]), ("tested", 1))
        self.assertEqual(sum(n["count"] for n in tree["nodes"] if not n["parent"]), 7)

    def test_process_and_original(self):
        body = "由于上游超时导致同步失败。先保留日志。随后回退配置。复测通过。尚未上线。"
        note = self.save("同步复盘", body)
        tree = self.refresh()
        item, = tree["items"]
        self.assertTrue(item["process"])
        self.assertEqual(item["atoms"], body.rstrip("。").split("。"))
        self.assertNotIn(body, json.dumps(tree, ensure_ascii=False))
        self.assertEqual(self.store.read(self.actor, note["id"])["body"], body)
        with self.store.db() as db:
            for table in ("atlas_entries", "atlas_state"):
                self.assertNotIn(body, str([tuple(r) for r in db.execute("SELECT * FROM " + table)]))

    def test_idempotent_delta_and_preview_undo(self):
        first = self.save("排班规则")
        preview = self.call("preview")
        fp = preview["fingerprint"]
        result = self.call("apply", fingerprint=fp)
        self.assertEqual(self.call("apply", fingerprint=fp), result)
        with self.store.db(True) as db:
            before = db.total_changes
            self.assertEqual(atlas.refresh(db, self.actor), result)
            self.assertEqual(db.total_changes, before)
        self.save("摄影构图")
        with self.assertRaises(ValueError):
            self.call("apply", fingerprint=fp)
        with self.store.db(True) as db:
            before = db.total_changes
            changed = atlas.refresh(db, self.actor)
            self.assertEqual(db.total_changes - before, 2)
        batch = changed["batch"]
        proposed = self.call("undo", batch=batch, preview=True)
        self.assertEqual([n["id"] for n in proposed["items"]], [first["id"]])
        self.assertEqual(self.call("tree"), changed)
        self.assertEqual(self.call("undo", batch=batch), proposed)
        self.assertEqual(self.refresh(), proposed)
        with self.assertRaises(ValueError):
            self.call("undo", batch=batch)
        self.assertEqual(len(self.call("preview")["items"]), 2)

    def test_rename_lock_and_revision(self):
        note = self.save("排班规则")
        original = self.refresh()
        root = original["nodes"][0]["id"]
        preview = self.call("preview")
        renamed = self.call("rename", id=root, name="团队轮班")
        with self.assertRaises(ValueError):
            self.call("apply", fingerprint=preview["fingerprint"])
        self.call("lock", id=root, locked=True)
        with self.assertRaises(ValueError):
            self.call("undo", batch=renamed["batch"])
        updated = self.save("数据库备份", old=note)
        self.assertEqual(self.call("tree")["items"], [])
        changed = self.refresh()
        self.assertEqual(self.path(changed, note["id"])[0], "团队轮班")
        self.assertEqual(changed["items"][0]["revision"], 2)
        self.assertTrue(changed["nodes"][0]["locked"])
        self.call("lock", id=root, locked=False)
        self.assertEqual(self.path(self.refresh(), updated["id"])[0], "数据库")

    def test_dossier_change_overrides_lock_and_stale_undo(self):
        note = self.save("接口复核", record=dict(topic="青枫"))
        root = self.refresh()["nodes"][0]["id"]
        batch = self.call("lock", id=root, locked=True)["batch"]
        before = self.call("preview")
        self.save("接口复核", old=note, record=dict(topic="晚竹"))
        with self.assertRaises(ValueError):
            self.call("apply", fingerprint=before["fingerprint"])
        with self.assertRaises(ValueError):
            self.call("undo", batch=batch)
        self.assertEqual(self.path(self.refresh(), note["id"])[0], "晚竹")

    def test_scope_sensitive_and_revoked(self):
        self.save("外部记录", actor=self.auth("B", "demo"))
        self.save("其他空间", actor=self.auth("A", "other"))
        self.save("草稿", status="draft")
        self.save("共享", scope="shared")
        self.save("归档", status="archived")
        self.save("联系方式", "示例 test@example.invalid")
        self.save("仅限本地", "合成")
        self.save("手机 １３８００００００００")
        self.save("客户姓名", "示例")
        self.save("本机路径", "/Users/fake/notes")
        note = self.save("排班手册")
        self.assertEqual([n["id"] for n in self.refresh()["items"]], [note["id"]])
        with self.store.db(True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS agent_private(project TEXT,owner TEXT,note TEXT)")
            db.execute("INSERT INTO agent_private VALUES('demo','A',?)", (note["id"],))
        self.assertFalse(self.call("tree")["nodes"])
        self.assertFalse(self.refresh()["items"])
        with self.store.db(True) as db:
            db.execute("DELETE FROM members WHERE project='demo' AND user='A'")
            self.assertIsNone(db.execute("SELECT * FROM atlas_state").fetchone())
        with self.assertRaises(PermissionError):
            self.refresh()

    def test_strict_and_other_member(self):
        self.save("排班手册")
        tree = self.refresh()
        uid = tree["nodes"][0]["id"]
        other = self.auth("B", "demo")
        self.save("排班手册", actor=other)
        with self.assertRaises(ValueError):
            self.call("lock", other, id=uid, locked=True)
        with self.assertRaises(ValueError):
            self.call("undo", other, batch=tree["batch"])
        for actor in (dict(self.actor, private=False), dict(self.actor, access="write")):
            with self.assertRaises(PermissionError):
                self.call("tree", actor)
        for op, payload in [("tree", dict(owner="B")), ("rename", dict(id=uid, name="test@example.invalid")),
                            ("lock", dict(id=uid, locked=1)), ("apply", dict(fingerprint=[])),
                            ("undo", dict(batch=tree["batch"], preview="yes"))]:
            with self.assertRaises(ValueError):
                self.call(op, **payload)
        self.assertEqual(self.call("tree"), tree)

    def test_concurrent_and_caller_rollback(self):
        self.save("网络排查")
        with self.assertRaises(RuntimeError), self.store.db(True) as db:
            atlas.refresh(db, self.actor)
            raise RuntimeError()
        self.assertFalse(self.call("tree")["items"])
        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(lambda _: self.refresh(), range(3)))
        self.assertEqual(len(set(r["batch"] for r in results)), 1)

    def test_snapshot_no_derived_grants(self):
        self.save("目录同步")
        self.refresh()
        with self.store.db(True) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS keeper_settings(
                    project TEXT,owner TEXT,enabled INTEGER,cloud INTEGER,binding TEXT,due REAL,
                    PRIMARY KEY(project,owner));
                CREATE TABLE IF NOT EXISTS keeper_grants(
                    project TEXT,owner TEXT,client TEXT PRIMARY KEY,created TEXT);
                CREATE TABLE IF NOT EXISTS keeper_requests(job TEXT PRIMARY KEY,client TEXT);
                CREATE TABLE IF NOT EXISTS adaptation_grants(
                    id TEXT PRIMARY KEY,project TEXT NOT NULL,owner TEXT NOT NULL,note TEXT NOT NULL,
                    revision INTEGER NOT NULL,fingerprint TEXT NOT NULL,state TEXT NOT NULL,
                    created TEXT NOT NULL,updated TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS adaptation_shares(
                    id TEXT PRIMARY KEY,permission TEXT NOT NULL UNIQUE REFERENCES adaptation_grants(id)
                    ON DELETE CASCADE,project TEXT NOT NULL,owner TEXT NOT NULL,title TEXT NOT NULL,
                    body TEXT NOT NULL,created TEXT NOT NULL,withdrawn TEXT);
                INSERT INTO keeper_settings VALUES('demo','A',1,1,'bound',0);
                INSERT INTO keeper_grants VALUES('demo','A','synthetic-grant','now');
                INSERT INTO keeper_requests VALUES('job','client');
                INSERT INTO adaptation_grants VALUES
                    ('a','demo','A','n1',1,'f1','pending','now','now'),
                    ('b','demo','A','n2',1,'f2','published','now','now'),
                    ('c','demo','A','n3',1,'f3','published','now','now'),
                    ('d','demo','A','n4',1,'f4','published','now','now');
                INSERT INTO adaptation_shares VALUES
                    ('b1','b','demo','A','example','copy','now',NULL),
                    ('c1','c','demo','B','example','copy','now',NULL),
                    ('d1','d','demo','A','example','copy','now','yesterday');
            """)
        snapshots.backup(self.store, self.root / "copy")
        snapshots.restore(self.root / "copy", self.root / "test", Stub())
        copied = Store(self.root / "test", Stub())
        with copied.db() as db:
            for table in ("atlas_state", "keeper_settings", "keeper_grants", "keeper_requests"):
                self.assertIsNone(db.execute("SELECT 1 FROM " + table).fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM atlas_entries").fetchone()[0], 1)
            self.assertEqual(dict(db.execute("SELECT id,state FROM adaptation_grants")),
                             {"a": "revoked", "b": "published", "c": "revoked", "d": "revoked"})
        self.assertTrue(self.call("tree")["items"])
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT state FROM adaptation_grants WHERE id='a'").fetchone()[0],
                             "pending")
        file = self.root / "copy/recall.sqlite"
        for sql in ("INSERT INTO keeper_settings VALUES('demo','A',1,1,'bound',0)", "INSERT INTO keeper_grants VALUES('demo','A','test','now')",
                    "UPDATE adaptation_grants SET state='pending' WHERE id='a'"):
            pristine = file.read_bytes()
            with closing(sqlite3.connect(file)) as db:
                db.execute(sql)
                db.commit()
            with self.assertRaises(ValueError):
                snapshots.inspect(file)
            file.write_bytes(pristine)

    def test_revoked_studio(self):
        self.save("数据库迁移")
        with self.store.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (self.actor["id"],))
        with self.assertRaises(PermissionError):
            self.call("preview")

    def test_learned_phrase_and_no_implicit_name_disclosure(self):
        first = self.save("凌霄编排规则")
        second = self.save("凌霄异常排查")
        other = self.save("数据库恢复演练")
        self.save("网络恢复演练")
        self.save("备份恢复演练")
        tree = self.refresh()
        directory = self.path(tree, first["id"])[0]
        self.assertEqual(self.path(tree, second["id"])[0], directory)
        self.assertNotIn("凌霄", json.dumps(tree["nodes"], ensure_ascii=False))
        self.assertEqual(self.path(tree, other["id"])[0], "数据库")

    def test_rename_and_lock_undo_are_independent(self):
        note = self.save("行程安排")
        t = self.refresh()
        root = t["nodes"][0]["id"]
        renamed = self.call("rename", id=root, name="短途出行")
        restored = self.call("undo", batch=renamed["batch"])
        self.assertEqual(self.path(restored, note["id"])[0], "行程")
        locked = self.call("lock", id=root, locked=True)
        self.assertTrue(locked["nodes"][0]["locked"])
        self.assertFalse(self.call("undo", batch=locked["batch"])["nodes"][0]["locked"])
        self.save("行程安排", old=note, status="archived")
        self.assertEqual(self.call("tree")["nodes"], [])
        self.assertFalse(self.refresh()["items"])

    def test_calendar_dates_do_not_hide_other_sensitive_fields(self):
        valid = self.save("服务器备份", "2024-02-29 复核完成。")
        self.save("非法日期", "2025-02-29")
        self.save("相邻编号", "2025-02-18-456")
        self.save("相邻数字", "138 2025-02-18")
        self.save("归档日期", "2025-02-18，电话 13800000000")
        self.save("访问凭据复核", "2025-02-18")
        self.save("限制日期", "2025-02-18 禁止分享")
        tree = self.call("preview")
        self.assertEqual([r["id"] for r in tree["items"]], [valid["id"]])
        self.assertEqual(tree["excluded"], 6)

    def test_locations_get_labels_only(self):
        examples = (
            ("数据库备份排查", "合成位置 /Users/demo_account/客户文件。复测通过。"),
            ("设备同步", r"合成位置 C:\Users\demo_account\账目"),
            ("挂载说明", "合成位置 /Volumes/demo_disk/archive"),
            ("网站跳转", "合成位置 https://example.invalid/a?tab=report"),
            ("服务地址：192.0.2.30", "合成位置，不得出现在摘要中"),
            ("代理网络", "合成位置 [2001:db8::1]:4000"),
            ("局域网设备", "合成位置 host-test.local:8080"),
            ("设备维护", "合成位置 ~/Downloads/cache"),
        )
        notes = [self.save(title, body, record=dict(topic="隐藏项目", branch="feature/demo"))
                 for title, body in examples]
        preview = self.call("preview")
        self.assertEqual(preview["excluded"], 0)
        self.assertEqual({r["id"] for r in preview["items"]}, {n["id"] for n in notes})
        self.assertEqual(self.path(preview, notes[0]["id"]), ["数据库", "备份"])
        tree = self.call("apply", fingerprint=preview["fingerprint"])
        self.assertEqual(self.refresh(), tree)
        for item in tree["items"]:
            self.assertTrue(item["redacted"])
            self.assertEqual(item["atoms"], [])
            self.assertFalse(item["process"])
            self.assertIn("已隐藏详情", item["summary"])
        data = json.dumps([tree, preview, self.call("tree")], ensure_ascii=False)
        with self.store.db() as db:
            for table in ("atlas_entries", "atlas_state", "atlas_labels"):
                data += str([tuple(r) for r in db.execute("SELECT * FROM " + table)])
        for marker in ("隐藏项目", "feature/demo", "demo_account", "demo_disk", "合成位置", "example.invalid",
                       "192.0.2.30", "2001:db8", "host-test", "客户文件", "Downloads", "账目", "复测通过"):
            self.assertNotIn(marker, data)

    def test_exclusions_are_scoped_counts_only(self):
        hidden = [
            self.save("禁止共享的资料", "https://example.invalid/path"),
            self.save("受限副本", "/Volumes/demo/不可外发"),
            self.save("保密项目", "192.0.2.9"),
            self.save("合成联系人", "https://example.invalid/a@example.invalid"),
            self.save("网络备份", "/Users/guest/13800000000"),
            self.save("本机路径", "/Users/fake/notes"),
            self.save("隔离样本", "https://example.invalid/密钥"),
            self.save("引用样本", "recall-key://synthetic"),
            self.save("未公开资料", "合成内容"),
        ]
        self.save("跨用户限制", "仅本地", actor=self.auth("B", "demo"))
        self.save("跨空间限制", "仅本地", actor=self.auth("A", "other"))
        self.save("草稿限制", "仅本地", status="draft")
        with self.store.db(True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS agent_private(project TEXT,owner TEXT,note TEXT)")
            db.execute("INSERT INTO agent_private VALUES('demo','A',?)", (hidden[-1]["id"],))
        for tree in (self.call("preview"), self.refresh(), self.call("tree")):
            self.assertEqual(tree["excluded"], len(hidden))
            self.assertEqual(tree["excluded_by_reason"],
                             dict(local_only=1, restricted=3, sensitive=4, unclassified_path=1))
            self.assertEqual((tree["items"], tree["nodes"]), ([], []))
            raw = json.dumps(tree, ensure_ascii=False)
            for note in hidden:
                for key in ("id", "title", "body"):
                    self.assertNotIn(note[key], raw)

    def test_locked_location_transition_and_stale_preview(self):
        note = self.save("数据库备份", "先准备材料。随后验证结果。", record=dict(topic="旧项目"))
        old = self.refresh()
        self.assertFalse(old["items"][0]["redacted"])
        self.call("lock", id=old["nodes"][0]["id"], locked=True)
        updated = self.save("网络故障", "https://example.invalid", old=note)
        tree = self.refresh()
        self.assertNotIn("旧项目", json.dumps(tree, ensure_ascii=False))
        self.assertTrue(tree["items"][0]["redacted"])
        preview = self.call("preview")
        self.save("网络故障", "禁止共享 https://example.invalid", old=updated)
        with self.assertRaises(ValueError):
            self.call("apply", fingerprint=preview["fingerprint"])
        self.assertFalse(self.call("tree")["items"])
        self.assertEqual(self.refresh()["excluded"], 1)
