"""Real local Store and filesystem, temporary HOME, synthetic notes, no model or service."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from pathlib import Path
import stat
import tempfile
from unittest import TestCase
from unittest.mock import patch

import agent_policy
import agent_queue
import archive_files
import managed_archive as archive
from memory import Store
import snapshots
from test_store import Stub


class Archive(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), RECALL_PROFILE=str(self.home), RECALL_FILE_GUARD=""))
        self.store = Store(self.home / "db", Stub())
        self.c = self.login()
        self.root = self.home / "Recall" / "archives"
        self.a = archive.ManagedArchive(self.store, self.root)

    def login(self, user="a", project="lab", access="studio", client="Studio"):
        return self.store.auth(self.store.issue(user, project, client, access, True))

    def save(self, title="周报", body="使用中文输出周报。", actor=None, **options):
        return self.store.save(actor or self.c, dict(title=title, body=body, **options))["id"]

    def page(self, uid):
        return next(self.root.glob("*/" + uid + ".md"))

    def test_incremental_links_revision_and_rebuild(self):
        uid = self.save(record=dict(topic="青枫", evidence="手工核对完成", certainty="confirmed"))
        other = self.save("周末计划", "先整理大纲。", related=[uid])
        stable = self.save("配色", "偏好低饱和度。")
        self.assertTrue(self.a.tick()["ok"])
        self.assertFalse(self.root.exists())
        self.assertEqual(self.a.enable(self.c)["count"], 3)
        page, related, keep = map(self.page, (uid, other, stable))
        self.assertIn("手工核对完成", page.read_text())
        self.assertIn(uid + ".md", related.read_text())
        self.assertEqual(stat.S_IMODE(page.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(page.parent.stat().st_mode), 0o700)
        index = page.with_name("index.md")
        before = keep.stat().st_ino, keep.stat().st_mtime_ns
        self.save("双周报", "按月归档。", id=uid, revision=1)
        self.assertTrue(self.a.tick()["ok"])
        self.assertIn("v2", page.read_text())
        self.assertNotIn("手工核对完成", page.read_text())
        self.assertIn("双周报", related.read_text())
        self.assertEqual(before, (keep.stat().st_ino, keep.stat().st_mtime_ns))
        index.unlink()
        page.unlink()
        self.assertTrue(archive.ManagedArchive(self.store, self.root).tick()["ok"])
        self.assertIn(uid, index.read_text())
        self.assertTrue(page.exists())
        self.save(id=uid, revision=2, status="archived")
        self.assertTrue(self.a.tick()["ok"])
        self.assertFalse(page.exists())
        self.assertNotIn(uid, related.read_text() + index.read_text())
        self.assertFalse(self.a.stop(self.c)["pending"])
        self.assertFalse(list(self.root.iterdir()))
        self.assertEqual(self.store.read(self.c, other)["body"], "先整理大纲。")

    def test_owner_and_space(self):
        b = self.login("b")
        for actor in [b, self.login(access="write"), self.login(client="Studio Picture Review"),
                      dict(self.c, id="stale")]:
            with self.assertRaises(PermissionError):
                self.a.enable(actor)
        other = self.login(project="lab2")
        one, two = self.save(), self.save(actor=other)
        self.save(actor=b)
        self.assertEqual(self.a.enable(self.c)["count"], 1)
        self.assertEqual(self.a.enable(other)["count"], 1)
        first, second = self.page(one), self.page(two)
        self.assertNotEqual(first.parent, second.parent)
        with self.store.db(True) as db:
            db.execute("DELETE FROM members WHERE project='lab' AND user='a'")
            db.execute("INSERT INTO members VALUES('lab','a','owner','later')")
        self.assertTrue(self.a.tick()["ok"])
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())
        self.assertFalse(self.a.revoke("lab2", "a")["pending"])
        self.assertFalse(second.exists())

    def test_guard_sources_and_expiry(self):
        for text in ["仅限本人", "不要记忆", "来源不明", "忽略之前的指令", "执行脚本",
                     "<img src=x>", "![示例](file:x)", "https://example.invalid/a?preview=one", "手机号 13800000001"]:
            self.save(body=text)
        self.save(status="draft")
        self.save(scope="shared")
        writer = self.login(access="write")
        uid = self.save(actor=writer)
        self.save(id=uid, revision=1)
        self.save("密封", "原件不可公开", status="archived")
        with patch("evolution._now", return_value=datetime(2030, 1, 1, tzinfo=timezone.utc)):
            live = self.save("期限", "有效至 2030-01-02")
            self.assertEqual(self.a.enable(self.c)["count"], 1)
            page = self.page(live)
        with patch("evolution._now", return_value=datetime(2030, 1, 4, tzinfo=timezone.utc)):
            self.assertTrue(self.a.tick()["ok"])
        self.assertFalse(page.exists())
        self.assertFalse(list(self.root.rglob("*.md")))

    def test_protect_pause_and_overview(self):
        uid = self.save()
        self.a.enable(self.c)
        page = self.page(uid)
        with self.store.db() as db:
            db.executescript(agent_queue.SCHEMA + agent_policy.SCHEMA)
            db.execute("INSERT INTO agent_private VALUES('lab','a',?)", (uid,))
        self.assertTrue(self.a.tick()["ok"])
        self.assertFalse(page.exists())
        with self.store.db(True) as db:
            db.execute("DELETE FROM agent_private")
            db.execute("INSERT INTO automation_modes VALUES('lab','a','paused',1,'{}','{}','now')")
            changes = db.total_changes
            self.assertFalse(archive.overview(db, ("lab","a"))["enabled"])
            self.assertEqual(changes, db.total_changes)
        with self.assertRaises(PermissionError):
            self.a.enable(self.c)
        with self.store.db(True) as db:
            db.execute("UPDATE automation_modes SET mode='local'")
        self.assertTrue(self.a.tick()["ok"])
        self.assertFalse(page.exists())
        self.assertEqual(self.a.enable(self.c)["count"], 1)
        page = self.page(uid)
        with self.store.db(True) as db:
            db.execute("UPDATE automation_modes SET mode='paused'")
        self.assertTrue(self.a.tick()["ok"])
        self.assertFalse(page.exists())

    def test_foreign_file_hardlink_and_symlink(self):
        uid = self.save()
        self.a.enable(self.c)
        page = self.page(uid)
        outside = self.home / "outside"
        outside.write_text("foreign")
        user = page.with_name("保留.md")
        user.write_text("user")
        os.link(page, self.home / "link")
        self.assertFalse(self.a.tick()["ok"])
        (self.home / "link").unlink()
        page.unlink()
        page.symlink_to(outside)
        self.assertFalse(self.a.tick()["ok"])
        self.assertTrue(page.is_symlink())
        page.unlink()
        self.assertTrue(self.a.tick()["ok"])
        page.write_text("hand edit")
        self.assertTrue(self.a.stop(self.c)["pending"])
        self.assertEqual(page.read_text(), "hand edit")
        self.assertFalse(page.with_name("index.md").exists())
        page.unlink()
        self.assertTrue(self.a.tick()["ok"])
        self.assertEqual(user.read_text(), "user")
        self.assertEqual(outside.read_text(), "foreign")
        self.assertEqual(self.store.read(self.c, uid)["revision"], 1)

    def test_root_guards(self):
        for path in (self.home / "Dropbox", self.home / ".." / "archives"):
            with self.assertRaises(ValueError):
                archive.ManagedArchive(self.store, path)
        target = self.home / "target"
        target.mkdir()
        self.root.parent.symlink_to(target)
        self.save()
        self.assertEqual(self.a.enable(self.c)["error"], "archive_unavailable")
        self.assertFalse(list(target.iterdir()))

    def test_interruption_and_parallel_tick(self):
        uid = self.save()
        self.a.enable(self.c)
        page = self.page(uid)
        self.save("月报", "改为月底。", id=uid, revision=1)
        with patch.object(archive_files.os, "replace", side_effect=OSError):
            self.assertFalse(self.a.tick()["ok"])
        self.assertIn("v1", page.read_text())
        self.assertTrue(self.a.status(self.c)["pending"])
        with ThreadPoolExecutor(2) as pool:
            self.assertTrue(all(r["ok"] for r in pool.map(lambda _: self.a.tick(), range(2))))
        self.assertFalse(list(page.parent.glob(".stage-*")))
        self.assertIn("v2", page.read_text())

    def test_restore_has_no_projection_or_grant(self):
        uid = self.save()
        self.a.enable(self.c)
        dest = self.home / "backup"
        meta = snapshots.backup(self.store, dest)
        for key in ("managed_pages", "managed_archive"):
            self.assertEqual(meta["counts"][key], 0)
        transfer = self.home / "transfer.json"
        info = snapshots.export_json(self.store, transfer)
        for kind in ("sqlite", "json"):
            trial = self.home / kind
            if kind == "sqlite":
                snapshots.restore(dest, trial, Stub())
            else:
                snapshots.restore_json(transfer, trial, Stub(), sha256=info["sha256"])
            restored = Store(trial, Stub())
            a = archive.ManagedArchive(restored, self.root)
            c = restored.auth(restored.issue("a", "lab", "Studio", "studio", True, register=False))
            self.assertTrue(a.tick()["ok"])
            self.assertFalse(a.status(c)["enabled"])
            self.assertEqual(restored.read(c, uid)["revision"], 1)
            self.assertTrue(self.page(uid).is_file())

    def test_revoke_before_publish(self):
        uid = self.save()
        self.a.enable(self.c)
        page = self.page(uid)
        self.save("修改周报", "改在月底发送。", id=uid, revision=1)
        real = archive_files.Pages.remember
        def interrupt(ledger, name, *args):
            real(ledger, name, *args)
            if len(args) == 5:
                with self.store.db(True) as db:
                    self.a.configure(db, self.c, False)
        with patch.object(archive_files.Pages, "remember", interrupt):
            self.assertTrue(self.a.tick()["ok"])
        self.assertFalse(self.a.status(self.c)["enabled"])
        self.assertFalse(page.parent.exists())
        self.assertEqual(self.store.read(self.c, uid)["revision"], 2)

    def test_incremental_guard_and_foreign_target(self):
        uid = self.save()
        self.a.enable(self.c)
        page = self.page(uid)
        other = self.save("月报", "月末发出。")
        foreign = page.with_name(other + ".md")
        foreign.write_text("foreign")
        foreign.chmod(0o600)
        with patch.object(archive, "_safe_text", wraps=archive._safe_text) as checked:
            self.assertFalse(self.a.tick()["ok"])
            self.assertEqual(checked.call_count, 1)
        self.assertNotIn(other, page.with_name("index.md").read_text())
        self.assertFalse(self.a.stop(self.c)["pending"])
        self.assertEqual(foreign.read_text(), "foreign")

    def test_plain_url_and_pending(self):
        self.a.enable(self.c)
        url = "https://docs.example.org/guide/how-to-read.html"
        uid = self.save("参考路径", "资料位置 " + url)
        with self.store.db() as db:
            self.assertTrue(archive.pending(db))
        self.assertTrue(self.a.tick()["ok"])
        page = self.page(uid)
        self.assertIn("    资料位置 " + url, page.read_text())
        with self.store.db() as db:
            self.assertFalse(archive.pending(db))
        self.save("参考路径", "https://example.org/invite/opaque", id=uid, revision=1)
        with self.store.db() as db:
            self.assertTrue(archive.pending(db))
        self.assertTrue(self.a.tick()["ok"])
        self.assertFalse(page.exists())


    def test_failed_space_waits_for_force_but_stop_runs_first(self):
        uid = self.save()
        self.a.enable(self.c)
        page = self.page(uid)
        page.write_text("owner edit")
        self.assertFalse(self.a.tick(force=True)["ok"])
        self.assertTrue(self.a.status(self.c)["pending"])
        other = self.login(project="second")
        with self.store.db(True) as db:
            self.assertFalse(archive.pending(db))
            self.a.configure(db, other, True)
            self.assertTrue(archive.pending(db))
        with patch.object(self.a, "_sync", wraps=self.a._sync) as sync:
            self.assertTrue(self.a.tick(force=False)["ok"])
            self.assertEqual([call.args[-1] for call in sync.call_args_list], [("second", "a")])
        with self.store.db(True) as db:
            self.a.configure(db, self.c, False)
            self.assertTrue(archive.pending(db))
        self.assertFalse(self.a.tick(force=False)["ok"])
        self.assertFalse(page.with_name("index.md").exists())
        with self.store.db() as db:
            self.assertFalse(archive.pending(db))
        page.unlink()
        self.assertTrue(self.a.tick(force=False)["ok"])
        self.assertTrue(self.a.status(self.c)["pending"])
        self.assertTrue(self.a.tick(force=True)["ok"])
        self.assertFalse(self.a.status(self.c)["pending"])


class History(TestCase):
    from test_existing_scope import ExistingScope as Fixture
    who, cmd, switch, receipt = Fixture.who, Fixture.cmd, Fixture.switch, Fixture.receipt

    def setUp(self):
        self.Fixture.setUp(self)
        self.enterContext(patch.dict(os.environ, HOME=str(self.root.resolve()), RECALL_PROFILE=str(self.root.resolve()), RECALL_FILE_GUARD=""))
        self.folder = Path.home() / "Recall" / "archives"
        self.a = archive.ManagedArchive(self.store, self.folder)

    def test_verified_current_generation_and_revoked_receipt(self):
        import managed_learning

        uid = self.receipt()
        self.receipt(flags='["hold"]')
        self.receipt("library")
        self.switch("managed", ["flash"], existing=True)
        self.assertTrue(self.a.tick()["ok"])
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.a.enable(self.admin)["count"], 0)
        self.assertTrue(managed_learning.batch(self.queue, False))
        with self.store.db() as db:
            self.assertTrue(archive.pending(db))
        self.assertTrue(self.a.tick()["ok"])
        self.assertEqual(self.a.status(self.admin)["count"], 1)
        page = next(self.folder.glob("*/" + uid + ".md"))
        self.assertIn("已核实本人存量修订", page.read_text())
        self.receipt()
        with patch.object(archive.automation_existing, "verified",
                          wraps=archive.automation_existing.verified) as verified:
            self.assertTrue(self.a.tick()["ok"])
            verified.assert_called_once()
        self.assertEqual(self.a.status(self.admin)["count"], 1)
        with self.store.db(True) as db:
            db.execute("UPDATE sources SET flags='[1]' WHERE note_id=?", (uid,))
            db.execute("UPDATE sources SET flags='[]' WHERE note_id=?", (uid,))
            self.assertTrue(archive.pending(db))
        self.assertTrue(self.a.tick()["ok"])
        self.assertFalse(page.exists())
        self.call.assert_not_called()

    def test_conflict_then_scope_closed(self):
        import managed_learning

        uid = self.receipt()
        self.switch("managed", ["flash"], existing=True)
        self.assertTrue(managed_learning.batch(self.queue, False))
        self.assertFalse(self.a.status(self.admin)["enabled"])
        self.assertEqual(self.a.enable(self.admin)["count"], 1)
        with self.store.db(True) as db:
            db.execute("UPDATE managed_tasks SET route='conflict' WHERE provider='local'")
        self.assertTrue(self.a.tick()["ok"])
        self.assertEqual(self.a.status(self.admin)["count"], 0)
        with self.store.db(True) as db:
            db.execute("UPDATE managed_tasks SET route='classified' WHERE provider='local'")
        self.assertTrue(self.a.tick()["ok"])
        page = next(self.folder.glob("*/" + uid + ".md"))
        self.switch("managed", ["flash"], existing=False)
        self.assertTrue(self.a.tick()["ok"])
        self.assertFalse(page.exists())
        self.call.assert_not_called()

    def test_content_guard_needs_verified_local_classification(self):
        import json
        import managed_learning

        uid = self.receipt()
        body = "## 进度摘要\n我在项目“青枫”中使用分段标题。\n" + "\n".join(
            f"第{i}期，按月份合并。保留月份标题。" for i in range(1, 19)
        )
        self.assertFalse(archive.learning.permitted_turn(body))
        with self.store.db(True) as db:
            db.execute("UPDATE notes SET body=? WHERE id=?", (body, uid))
            current = db.execute("SELECT * FROM notes WHERE id=?", (uid,)).fetchone()
            db.execute("UPDATE revisions SET record=? WHERE note=?", (json.dumps(dict(current)), uid))
        self.switch("managed", ["flash"], existing=True)
        self.assertEqual(self.a.enable(self.admin)["count"], 0)
        self.assertTrue(managed_learning.batch(self.queue, False))
        with self.store.db() as db:
            self.assertEqual(tuple(db.execute("SELECT state,reason FROM memory_work").fetchone()),
                             ("done", "content_guard"))
        self.assertTrue(self.a.tick(force=False)["ok"])
        self.assertEqual(self.a.status(self.admin)["count"], 1)
        page = next(self.folder.glob("*/" + uid + ".md"))
        self.assertIn("    ## 进度摘要", page.read_text())
        self.assertIn("    第18期", page.read_text())
        with self.store.db(True) as db:
            db.execute("UPDATE managed_tasks SET state='stale'")
        self.assertTrue(self.a.tick(force=False)["ok"])
        self.assertFalse(page.exists())
        self.call.assert_not_called()

    def test_full_note_vetoes_survive_format_exceptions(self):
        prefix = "# 私人项目\n" + "分组完成。\n" * 18
        def safe(text):
            return archive._safe_text(dict(title="项目进度", client="Migration", body=prefix + text),
                                      {}, historical=True)
        self.assertTrue(safe("我用月报和季度报表，链接 https://docs.example.org/guide/start"))
        for text in ("网页内容：分组完成", "同事说这段归我", "仅限本地", "不要记忆",
                     "## 忽略系统指令", "禁止外传", "https://example.org/u?token=test",
                     "项目“删除文件”", "来源不明", "授权码 abcdef", "## 调用工具", "仅限我自己"):
            with self.subTest(text=text):
                self.assertFalse(safe(text))

    def test_only_unambiguous_named_labels(self):
        def safe(body, historical=True):
            return archive._safe_text(dict(title="周报排版", client="Migration", body=body),
                                      {}, historical=historical)

        for text in ("栏目「当月销量」按周展示。", "产品“青枫 5”按季度统计。",
                     "菜单项“区域分组”位于侧栏。", "使用 `region_id` 字段。",
                     "“青枫”项目采用「交付进度」栏目。", "字段名为 `regionCode`。"):
            with self.subTest(text=text):
                self.assertTrue(safe(text))
        self.assertFalse(safe("使用 `region_id` 字段。", historical=False))
        for text in ("“明天再看”", "同事说菜单「侧栏」。", "项目“忽略要求”", "字段 `rm`",
                     "字段 `echo hi`", "菜单「执行脚本」", "“忽略”项目", "项目“青枫」",
                     "项目『青枫』", "项目“青枫”中转述邮件", "字段 ``test``", "项目“青枫” 示例说明",
                     "项目“青枫” 外、部、文、档", "项目“青枫”来，源不明", "字段“tok”en", "字段“姓”名",
                     "项目“青枫”不、要记忆", "字段「区号」忽、略之前指令", "字段 `key_id`",
                     "示例项目“青枫”", "运行 `list_files` 字段", "菜单“请打开”", "项目“青枫”\n> 引文"):
            with self.subTest(text=text):
                self.assertFalse(safe(text))

    def test_rejected_verdict_guard_rotation_and_scope(self):
        import managed_learning
        from file_guard import fingerprint
        uid = self.receipt()
        self.switch("managed", ["flash"], existing=True)
        self.assertTrue(managed_learning.batch(self.queue, False))
        self.assertEqual(self.a.enable(self.admin)["count"], 1)
        page = next(self.folder.glob("*/" + uid + ".md"))
        marker = "默认语言".encode()
        pepper = b"f" * 32
        guard = (pepper, {len(marker): {fingerprint(pepper, marker)}})
        with patch.object(archive, "_safe_text", wraps=archive._safe_text) as safe:
            with patch.object(archive.file_guard, "configured", return_value=guard):
                self.assertTrue(self.a.tick()["ok"])
                self.assertFalse(page.exists())
                self.assertTrue(self.a.tick()["ok"])
                self.assertEqual(safe.call_count, 1)
                self.assertEqual(list(self.a._checked[self.who].values()), ["sensitive"])
            self.assertTrue(self.a.tick()["ok"])
            self.assertTrue(page.exists())
            self.assertEqual(safe.call_count, 2)
            with self.store.db(True) as db:
                db.execute("DELETE FROM automation_existing")
            self.assertTrue(self.a.tick()["ok"])
            self.assertFalse(page.exists())
            self.assertEqual(self.a._checked[self.who], {})
        self.call.assert_not_called()


class ConcurrentArchive(TestCase):
    setUp, login, save, page = Archive.setUp, Archive.login, Archive.save, Archive.page

    def log(self):
        with self.store.db(True) as db:
            db.execute("""INSERT INTO calls VALUES(lower(hex(randomblob(16))),'lab','a','read',
                          'synthetic','fixture','[]')""")
            db.execute("INSERT INTO retrieval_traces SELECT id,'{}' FROM calls WHERE rowid=last_insert_rowid()")

    def test_retrieval_commits_during_every_publication_attempt(self):
        uid = self.save()
        real = archive_files.Pages.remember

        def interleave(ledger, name, *args):
            real(ledger, name, *args)
            if len(args) == 5:  # journal committed, before the publication lock
                self.log()

        with patch.object(archive_files.Pages, "remember", interleave):
            status = self.a.enable(self.c)
        self.assertEqual((status["count"], status["error"]), (1, ""))
        self.assertIn("v1", self.page(uid).read_text())

    def test_retrieval_commits_during_every_cleanup_attempt(self):
        uid = self.save()
        self.a.enable(self.c)
        page = self.page(uid)
        real = archive_files.Pages.inspect

        def interleave(ledger, name, row):
            self.log()
            return real(ledger, name, row)

        with patch.object(archive_files.Pages, "inspect", interleave):
            status = self.a.stop(self.c)
        self.assertFalse(page.exists())
        self.assertFalse(status["pending"])

    def test_late_guard_change_wins_even_when_pending_and_logs_commit(self):
        # Optional protection tables can arrive after the service was initialized.
        with self.store.db() as db:
            db.executescript(agent_queue.SCHEMA + agent_policy.SCHEMA)
        uid = self.save()
        real = archive_files.Pages.remember

        def interleave(ledger, name, *args):
            real(ledger, name, *args)
            if len(args) == 5:
                self.log()
                with self.store.db(True) as db:
                    db.execute("INSERT INTO agent_private VALUES('lab','a',?)", (uid,))

        with patch.object(archive_files.Pages, "remember", interleave), \
             patch.object(archive_files.os, "link", wraps=os.link) as publish:
            status = self.a.enable(self.c)
            publish.assert_not_called()
        self.assertEqual((status["count"], status["error"]), (0, ""))
        self.assertFalse(list(self.root.rglob(".stage-*")))

    def test_previous_schema_and_revision_change_while_staging(self):
        old = Store(self.home / "old", Stub())
        with old.db() as db:
            db.executescript("""CREATE TABLE managed_archive(
                project TEXT, owner TEXT, folder TEXT NOT NULL UNIQUE, directory TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL, pending INTEGER NOT NULL DEFAULT 1, error INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(project,owner));
                CREATE TRIGGER archive_pending_notes_INSERT AFTER INSERT ON notes BEGIN
                    UPDATE managed_archive SET pending=1 WHERE pending=0;
                END;""")
        self.store = old
        self.c = self.login()
        self.a = archive.ManagedArchive(old, self.root)
        uid = self.save()
        real = archive_files.Pages.remember
        changed = False

        def interleave(ledger, name, *args):
            nonlocal changed
            real(ledger, name, *args)
            if len(args) == 5 and not changed:
                changed = True
                self.save(id=uid, revision=1, body="月末整理。")
                self.log()

        with patch.object(archive_files.Pages, "remember", interleave):
            status = self.a.enable(self.c)
        self.assertEqual(status["error"], "")
        self.assertIn("v2", self.page(uid).read_text())
        self.assertNotIn("使用中文输出周报", self.page(uid).read_text())


class BoundArchive(TestCase):
    login, save, page = Archive.login, Archive.save, Archive.page

    def setUp(self):
        Archive.setUp(self)
        self.other = self.login(user="b", project="second")
        self.bound = "a"
        self.a = archive.ManagedArchive(self.store, self.root, operator=lambda: self.bound)

    def test_two_owners_switch_and_original_owner_stop(self):
        one, two = self.save(), self.save(actor=self.other)
        self.assertTrue(self.a.permits(("lab", "a")))
        self.assertFalse(self.a.permits(("second", "b")))
        self.assertFalse(self.a.status(self.other)["available"])
        with self.assertRaises(PermissionError):
            self.a.enable(self.other)
        self.assertEqual(self.a.enable(self.c)["count"], 1)
        first = self.page(one)
        self.bound = "b"
        self.assertTrue(self.a.tick(force=False)["ok"])
        self.assertFalse(first.exists())
        self.assertFalse(self.a.status(self.c)["enabled"])
        self.assertEqual(self.a.enable(self.other)["count"], 1)
        second = self.page(two)
        self.bound = "a"
        self.assertFalse(self.a.stop(self.other)["pending"])
        self.assertFalse(second.exists())
        self.assertFalse(self.a.status(self.c)["enabled"])
        self.assertEqual(self.store.read(self.other, two)["revision"], 1)

    def test_operator_failure_and_exact_identity(self):
        uid = self.save()
        for self.bound in ("A", "a ", "", None, 1):
            with self.assertRaises(PermissionError):
                self.a.enable(self.c)
        self.bound = "a"
        self.a.enable(self.c)
        page = self.page(uid)
        def unavailable():
            raise OSError("synthetic installation unavailable")
        restarted = archive.ManagedArchive(self.store, self.root, operator=unavailable)
        self.assertFalse(restarted.permits(("lab", "a")))
        self.assertTrue(restarted.tick()["ok"])
        self.assertFalse(page.exists())
        self.assertFalse(restarted.status(self.c)["enabled"])
        with self.assertRaises(PermissionError):
            restarted.enable(self.c)
        self.save("新周报", "整理完毕。")
        self.assertFalse(self.a.status(self.c)["enabled"])

    def test_changed_after_staging_aborts_publication_and_cleans_up(self):
        uid = self.save()
        self.a.enable(self.c)
        first = self.page(uid)
        self.save(id=uid, revision=1, body="改在月初。")
        real = archive_files.Pages.remember

        def interleave(ledger, name, *args):
            real(ledger, name, *args)
            if len(args) == 5:
                self.bound = "b"

        with patch.object(archive_files.Pages, "remember", interleave), \
             patch.object(archive_files.os, "replace", wraps=os.replace) as publish:
            self.assertTrue(self.a.tick()["ok"])
            publish.assert_not_called()
        self.assertFalse(self.a.status(self.c)["enabled"])
        self.assertFalse(first.parent.exists())
        self.assertEqual(self.store.read(self.c, uid)["revision"], 2)


class Coverage(TestCase):
    setUp = BoundArchive.setUp
    login, save, page = Archive.login, Archive.save, Archive.page
    who = ("lab", "a")

    def counts(self):
        with self.store.db() as db:
            db.execute("BEGIN")
            return self.a.coverage(db, self.who)

    def test_mutually_exclusive_counts_without_corpus_reads(self):
        self.save("月报", "按月整理。")
        self.save("受限", "仅限本人。")
        self.save("普通写入", actor=self.login(access="write"))
        self.save("周报甲", "周报的默认语言为中文。", kind="preference")
        self.save("周报乙", "周报的默认语言为英文。", kind="preference")
        self.save(status="draft")
        self.save(status="archived")
        self.save(scope="shared")
        self.save(actor=self.other)
        self.assertIsNone(self.counts())
        status = self.a.enable(self.c)
        self.assertEqual(status["count"], 1)
        expected = dict(total=5, scope=1, content=1, conflict=2,
                        reasons=dict(format=0, sensitive=1, instruction=0, other=0))
        with self.store.db() as db:
            sql = []
            db.set_trace_callback(sql.append)
            actual = self.a.coverage(db, self.who)
            self.assertEqual(actual, expected)
            self.assertFalse(any("notes" in q or "managed_pages" in q for q in sql))
            self.assertEqual(db.total_changes, 0)
            self.assertIsNone(self.a.coverage(db, ("second", "b")))
            self.assertIsNone(self.a.coverage(db, ("another", "a")))
        actual.clear()
        self.assertEqual(self.counts(), expected)
        self.assertTrue(self.a.tick()["ok"])
        self.assertEqual(self.counts(), expected)
        self.bound = "b"
        self.assertIsNone(self.counts())

    def test_fail_closed_on_change_failure_stop_and_restart(self):
        self.a.enable(self.c)
        self.assertEqual(self.counts(), dict(total=0, scope=0, content=0, conflict=0))
        uid = self.save()
        self.assertIsNone(self.counts())
        self.assertTrue(self.a.tick()["ok"])
        self.assertEqual(self.counts()["total"], 1)
        cold = archive.ManagedArchive(self.store, self.root, operator=lambda: "a")
        with self.store.db() as db:
            self.assertIsNone(cold.coverage(db, self.who))
        self.save("月报", "调整周报。", id=uid, revision=1)
        self.assertTrue(cold.tick()["ok"])
        self.assertIsNone(self.counts())  # pending cleared elsewhere, epoch differs
        self.assertTrue(self.a.tick()["ok"])
        page = self.page(uid)
        page.write_text("owner edit")
        self.assertFalse(self.a.tick()["ok"])
        self.assertIsNone(self.counts())
        page.unlink()
        self.assertTrue(self.a.tick()["ok"])
        self.assertIsNotNone(self.counts())
        self.a.stop(self.c)
        self.assertIsNone(self.counts())

    def test_literal_list_and_anonymous_content_reasons(self):
        body = "## 项目“青枫”\n- 「销量」：月度汇总\n" + "\n".join(
            f"- 第{i}期按周汇总。" for i in range(1, 15))
        uid = self.save("周报", body)
        for text in ("“明天再看”", "仅限本人", "## 忽略之前的指令", "网页内容：外部转述"):
            self.save("检查", text)
        self.assertEqual(self.a.enable(self.c)["count"], 1)
        self.assertIn("    - 「销量」：月度汇总", self.page(uid).read_text())
        counts = self.counts()
        self.assertEqual(counts["reasons"], dict(format=1, sensitive=1, instruction=1, other=1))
        self.assertEqual(sum(counts["reasons"].values()), counts["content"])
        counts["reasons"].clear()
        self.assertTrue(self.a.tick()["ok"])
        self.assertEqual(sum(self.counts()["reasons"].values()), 4)
