"""Owner-only scheduling and live evidence. All stores and providers are synthetic."""
import time
from unittest import TestCase

import managed_learning as managed
import test_managed_learning as fixture


class Maintenance(TestCase):
    who = fixture.ManagedLearning.who
    proof = fixture.ManagedLearning.proof
    for name in ("setUp", "mode", "save", "key", "drain", "reply"):
        locals()[name] = getattr(fixture.ManagedLearning, name)

    def test_cadence_advances_deadline_and_preserves_admission(self):
        self.mode("managed")
        self.save("青枫项目的开发", "导出已实现。")
        self.drain()
        with self.store.db(True) as db:
            self.assertEqual(managed.cadence(db, self.who), dict(review_days=7, conflict_days=1))
            before = db.execute("SELECT due FROM memory_work").fetchone()[0]
            for normal, fast in ((0, 0), (3, 4), (91, 1), (7, True), (7.0, 1)):
                with self.assertRaises(ValueError):
                    managed.set_cadence(db, self.who, review_days=normal, conflict_days=fast)
            with self.assertRaises(PermissionError):
                managed.set_cadence(db, ("lab", "none"), review_days=3, conflict_days=1)
            for _ in range(2):
                managed.set_cadence(db, self.who, review_days=3, conflict_days=2)
            self.assertEqual(db.execute("SELECT due FROM memory_work").fetchone()[0], before - 4*86400)
            self.assertEqual(managed.overview(db, self.who)["cadence"]["conflict_days"], 2)
            self.assertEqual(managed.cadence(db, ("lab", "b"))["review_days"], 7)
            db.execute("UPDATE memory_work SET due=1")
        self.drain()
        self.drain(True)
        self.assertEqual(self.call.call_count, 1)
        with self.store.db() as db:
            self.assertAlmostEqual(db.execute("SELECT due FROM memory_work").fetchone()[0],
                                   time.time() + 3*86400, delta=5)

    def test_live_filing_locator_without_cloud_or_inferred_destination(self):
        self.mode("local")
        n = self.save("青枫项目的测试", "回归测试已通过。尚未发布。")
        mixed = self.save("青枫项目的情况", "已记录。" * 130 + "海蓝项目尚未完成。")
        unnamed = self.save("汇报", "回归测试已通过。")
        with self.store.db(True) as db:
            pick = managed.filing_candidate
            locator = pick(db, self.who, n["id"], 1)
            self.assertEqual((locator["topic"], locator["stage"]), ("青枫", "tested"))
            self.assertNotIn("body", locator)
            self.assertFalse(pick(db, self.who, mixed["id"], 1))
            self.assertFalse(pick(db, self.who, unnamed["id"], 1))
            self.assertFalse(pick(db, ("lab", "b"), n["id"], 1))
            self.assertFalse(pick(db, self.who, n["id"], 2))
            db.execute("UPDATE learn_installations SET paused=1")
            self.assertFalse(pick(db, self.who, n["id"], 1))
        self.call.assert_not_called()

    def deliver(self, text, *, client=None, channel="hermes", key=None, origin="user", event=None):
        import learn_store
        import learn_worker
        from memory import digest

        delivery = learn_store.Delivery(event_id=digest(event or text), occurred_at=int(time.time()),
                                        channel=channel, items=[dict(origin=origin, snippet=text)])
        result = learn_store.enqueue(self.queue, client or self.writer, delivery, key or self.proof)
        if not result["accepted"]:
            return result
        self.assertTrue(learn_worker.batch(self.queue, False))
        with self.store.db() as db:
            return dict(db.execute("SELECT * FROM learn_events ORDER BY rowid DESC LIMIT 1").fetchone())

    def test_second_source_is_a_revocable_receipt_not_a_new_vote(self):
        import learn_store

        codex = self.key("a", "Codex")
        with self.store.db(True) as db:
            learn_store.bind(db, self.who, codex["id"], True, "codex", "Desk B")
            learn_store.pin(db, self.who, codex["id"], "7"*64)
        self.mode("local")
        first = self.deliver("我的默认语言是中文。")
        uid = first["note"]
        kwargs = dict(client=codex, channel="codex", key="7"*64)
        extra = self.deliver("My default language is Chinese.", **kwargs)
        self.assertEqual((extra["status"], extra["body"], extra["evidence"]), ("ignored", "", ""))
        self.assertEqual(self.deliver("My default language is Chinese.", **kwargs)["status"], "duplicate")
        with self.store.db(True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM revisions").fetchone()[0], 1)
            self.assertFalse(managed.supports(db, ("lab", "b"), uid, 1))
            support, = managed.supports(db, self.who, uid, 1)
            self.assertEqual(support, dict(event=extra["id"], occurred=extra["occurred"], channel="codex"))
            learn_store.pin(db, self.who, codex["id"], "6"*64)
            self.assertFalse(managed.supports(db, self.who, uid, 1))
        changed = self.deliver("My default language changed from Chinese to English.")
        self.assertEqual((changed["status"], changed["note"], changed["revision"]), ("updated", uid, 2))
        self.assertIn("English", changed["body"])
        self.assertEqual(self.deliver("我的默认语言是英语。")["status"], "ignored")
        self.assertEqual(self.deliver("我的默认语言是繁体中文。")["status"], "pending")
        with self.store.db() as db:
            self.assertFalse(managed.supports(db, self.who, uid, 1))
            self.assertEqual(len(managed.supports(db, self.who, uid, 2)), 1)
        self.call.assert_not_called()

    def test_rejected_experience_does_not_reopen(self):
        import learn_api

        self.mode("local")
        text = "蓝杉项目的回归测试已通过。"
        first = self.deliver(text, origin="assistant")
        self.assertEqual(first["status"], "pending")
        with self.store.db(True) as db:
            learn_api.review(db, self.queue, self.who, learn_api.Review(
                op="reject", ids=[first["id"]], version=1))
        second = self.deliver(text, origin="assistant", event="next")
        self.assertEqual((second["status"], second["evidence"]), ("ignored", ""))
        self.assertEqual(self.deliver("蓝杉项目的单元测试已通过。", origin="assistant")["status"], "pending")

    def test_old_samples_decay_and_repetitions_never_override_current_value(self):
        self.mode("local")
        phrase = "请用中文回答。"
        for i, age in enumerate((50*86400, 35*86400, 20, 10)):
            row = self.deliver(phrase, event=str(i))
            if i < 3:
                self.assertEqual(row["status"], "ignored")
                with self.store.db(True) as db:
                    db.execute("UPDATE learn_clients SET since=0")
                    db.execute("UPDATE learn_settings SET since=0")
                    db.execute("UPDATE learn_events SET occurred=? WHERE id=?",
                               (int(time.time()) - age, row["id"]))
        self.assertEqual(row["status"], "added")
        for i in range(4):
            result = self.deliver("请用英文回答。", event="other"+str(i))
            self.assertEqual(result["status"], "ignored")
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM notes").fetchone()[0], 1)

    def test_no_new_inbox_due_check_finds_next_dependency_once(self):
        self.mode("local")
        base = self.save("琥珀报表字段规范", "琥珀报表字段规范要求保留序号。")
        peer = self.save("回执校验", "导出功能依赖《琥珀报表字段规范》。")
        # First pass made before the lexical index could find a peer.
        from unittest.mock import patch
        with patch("agent_tools.Lookup.neighbor", return_value=None):
            self.drain()
        with self.store.db(True) as db:
            self.assertFalse(managed.suggestions(db, self.who, self.queue)["items"])
            db.execute("UPDATE memory_work SET due=1")
        self.drain()
        with self.store.db(True) as db:
            job, = managed.suggestions(db, self.who, self.queue)["items"]
            self.assertEqual((job["route"], job["trigger"]), ("related", "review"))
            self.assertEqual({r["note"] for r in job["suggestions"][0]["evidence"]},
                             {base["id"], peer["id"]})
            managed.review(db, self.who, self.queue, job["job"], "reject")
            db.execute("UPDATE memory_work SET due=1")
        self.drain()
        self.mode("managed")
        self.drain()
        self.drain(True)
        self.call.assert_not_called()
        with self.store.db() as db:
            self.assertFalse(managed.suggestions(db, self.who, self.queue)["items"])

    def test_whole_property_merge_hint_and_opposite_evidence(self):
        self.mode("local")
        self.save("部署地点", "海蓝服务部署在甲机。")
        self.save("运行节点", "海蓝服务运行在甲机。")
        self.drain()
        with self.store.db(True) as db:
            job, = managed.suggestions(db, self.who, self.queue)["items"]
            self.assertEqual(job["route"], "duplicate")
            self.assertEqual(len(job["suggestions"][0]["evidence"]), 2)
            managed.review(db, self.who, self.queue, job["job"], "accept")
            self.assertEqual(db.execute("SELECT count(*) FROM notes WHERE status='active'").fetchone()[0], 2)
        opposite = self.save("运行地点", "海蓝服务部署在乙机。")
        self.drain()
        with self.store.db(True) as db:
            jobs = managed.suggestions(db, self.who, self.queue)["items"]
            self.assertIn("conflict", [j["route"] for j in jobs])
            managed.set_cadence(db, self.who, review_days=4, conflict_days=2)
            due = db.execute("""SELECT w.due FROM memory_work w JOIN memory_events e ON e.id=w.event
                WHERE e.note=?""", (opposite["id"],)).fetchone()[0]
            self.assertAlmostEqual(due, time.time() + 2*86400, delta=5)
        self.call.assert_not_called()

    def test_veto_stops_queued_sibling_and_late_result_keeps_ledger(self):
        self.mode("managed")
        self.save("数据汇总服务甲", "数据汇总服务已发布。")
        self.save("数据汇总服务乙", "数据汇总服务未发布。")
        self.drain()

        def veto(*args):
            with self.store.db(True) as db:
                row, = managed.suggestions(db, self.who, self.queue)["items"]
                managed.review(db, self.who, self.queue, row["job"], "reject")
            return self.reply(*args)

        self.call.side_effect = veto
        self.drain(True)
        self.mode("managed")
        self.drain()
        self.drain(True)
        self.call.assert_called_once()
        with self.store.db() as db:
            self.assertFalse(managed.suggestions(db, self.who, self.queue)["items"])
            self.assertEqual(db.execute("SELECT count(*) FROM agent_ledger").fetchone()[0], 1)

    def test_progress_and_remedy_need_direct_evidence(self):
        self.mode("local")
        report = self.save("青枫项目的回归", "导出测试已通过，尚未发布。")
        self.drain()
        fix = self.save("队列故障处理", "队列超时，调整并发后复测通过。")
        self.drain()
        self.save("字体异常", "字体异常，计划替换，复测通过后再决定。")
        self.drain()
        with self.store.db() as db:
            jobs = managed.suggestions(db, self.who, self.queue)["items"]
            self.assertCountEqual([(k["kind"], k["evidence"][0]["quote"])
                                   for j in jobs for k in j["suggestions"]],
                                  [("event", report["body"]), ("experience", fix["body"])])
            self.assertEqual(managed.handoffs(db, self.who)[0]["evidence"][0]["stage"], "tested")
            self.assertFalse(db.execute("SELECT 1 FROM project_records").fetchone())

    def test_due_window_sees_past_two_previously_examined_pairs(self):
        self.mode("local")
        for _ in range(2):
            self.save("琥珀报表字段规范", "琥珀报表字段规范要求保留序号。")
            self.save("回执校验", "导出功能依赖《琥珀报表字段规范》。")
        self.drain()
        with self.store.db(True) as db:
            jobs = managed.suggestions(db, self.who, self.queue)["items"]
            self.assertCountEqual([r["route"] for r in jobs], ["duplicate", "duplicate"])
            db.execute("UPDATE memory_work SET due=1")
        self.drain()
        with self.store.db() as db:
            links = [r for r in managed.suggestions(db, self.who, self.queue)["items"]
                     if r["route"] == "related"]
            self.assertTrue(links)
            self.assertTrue(all(r["trigger"] == "review" for r in links))
            self.assertFalse(db.execute("SELECT 1 FROM agent_ledger").fetchone())

    def test_refused_pair_cancels_reserved_route_before_dispatch(self):
        self.mode("managed")
        self.save("数据汇总服务甲", "数据汇总服务已发布。")
        self.save("数据汇总服务乙", "数据汇总服务未发布。")
        self.drain()
        with self.store.db(True) as db:
            item, = managed.suggestions(db, self.who, self.queue)["items"]
            self.assertTrue(db.execute("SELECT 1 FROM managed_tasks WHERE state='queued'").fetchone())
            managed.review(db, self.who, self.queue, item["job"], "reject")
        self.drain(True)
        self.call.assert_not_called()
        with self.store.db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM agent_ledger").fetchone())

    def test_filing_disposition_shares_empty_snapshot_hints_and_never_guesses(self):
        from unittest.mock import patch
        import managed_evidence

        self.mode("local")
        unique = self.save("青枫项目的开发", "已实现导出。")
        multiple = self.save("青枫项目的进度", "海蓝项目已实现导出。")
        plain = self.save("营销工作台", "整理季度活动的表格。")
        with self.store.db() as db, patch.object(
                managed_evidence, "weights", wraps=managed_evidence.weights) as weights:
            db.execute("BEGIN")
            hints = managed_evidence.weights(db, self.who)
            self.assertEqual(hints, {})
            for row, state in ((unique, None), (multiple, "review"), (plain, "private")):
                args = db, self.who, row["id"], 1
                candidate = managed.filing_candidate(*args, hints=hints)
                status = managed.filing_disposition(*args, hints=hints)
                if state:
                    self.assertIsNone(candidate)
                    self.assertEqual(status["state"], state)
                    self.assertEqual(set(status), {"state", "reason"})
                else:
                    self.assertEqual(candidate["topic"], "青枫")
                    self.assertIsNone(status)
            weights.assert_called_once_with(db, self.who)

    def test_filing_disposition_returns_nothing_for_ineligible_sources(self):
        self.mode("managed")
        plain = self.save("汇报", "导出已完成。")
        restricted = self.save("说明", "账户密码需要更新。")
        unpaired = self.save("通知", "文档已完成。", self.key("a", "Unbound"))
        status = managed.filing_disposition
        with self.store.db(True) as db:
            self.assertEqual(status(db, self.who, plain["id"], 1)["state"], "private")
            for row in (restricted, unpaired):
                self.assertIsNone(status(db, self.who, row["id"], 1))
            self.assertIsNone(status(db, ("lab", "b"), plain["id"], 1))
            self.assertIsNone(status(db, self.who, plain["id"], 2))
            db.execute("UPDATE learn_installations SET paused=1")
            self.assertIsNone(status(db, self.who, plain["id"], 1))
        self.call.assert_not_called()

    def test_filing_short_subject_is_local_only_and_never_a_milestone(self):
        import managed_evidence
        import memory_events

        self.mode("local")
        for text, topic in (("我确认青枫项目必须完成回归测试。", "青枫"),
                            ("我确认海蓝项目要求保留版本。", "海蓝"),
                            ("我确认琥珀项目完成回归测试。", "琥珀"),
                            ("我确认紫杉项目的输出格式为双栏。", "紫杉"),
                            ("我确认银杏项目决定采用双栏。", "银杏")):
            with self.subTest(text=text):
                row = self.deliver(text)
                self.assertEqual(row["status"], "added")
                args = self.who, row["note"], row["revision"]
                with self.store.db() as db:
                    result = managed.filing_candidate(db, *args)
                    self.assertEqual(result["topic"], topic)
                    self.assertIsNone(managed.filing_disposition(db, *args))
                    if topic in ("青枫", "海蓝", "琥珀"):
                        self.assertEqual(result["stage"], "unknown")
                        event = memory_events.lookup(db, *args)
                        note = managed_evidence.source(db, self.who, event, {})
                        self.assertFalse(managed_evidence.handoff(db, self.who, note))
        self.call.assert_not_called()

    def test_filing_subject_must_be_unique_and_explicit(self):
        self.mode("local")
        for title, body in (("青枫项目要求回归", "海蓝项目必须保留原稿。"),
                            ("青枫项目的验收", "新青枫项目必须复测。"),
                            ("上述项目的决定", "上述项目决定改用双栏。"),
                            ("当前项目要求", "当前项目必须保留原稿。"),
                            ("某个项目必须执行", "某个项目必须完成测试。"),
                            ("青枫项目要求", "青枫项目要求保留海蓝项目的格式。"),
                            ("分工", "青枫和海蓝项目必须同步。")):
            row = self.save(title, body)
            with self.store.db() as db:
                args = db, self.who, row["id"], row["revision"]
                self.assertIsNone(managed.filing_candidate(*args))
                self.assertEqual(managed.filing_disposition(*args)["state"], "review")

    def test_one_due_cycle_four_traceable_reviews_without_redispatch(self):
        from unittest.mock import patch
        import dossier

        self.mode("managed")
        self.call.side_effect = lambda provider, model, message: fixture.models.Reply(
            {"proposals": []}, fixture.USAGE, fixture.models.VERSIONS[provider][-1])
        now = int(time.time())
        expected = {
            "duplicate": ("海蓝服务部署在甲机。", "海蓝服务运行在甲机。"),
            "related": ("导出功能依赖《琥珀报表字段规范》。", "琥珀报表字段规范要求保留序号。"),
            "conflict": ("山茶服务端口为7201。", "山茶服务端口为7301。"),
            "progress": ("回归测试已通过，验证单 QA-307，尚未发布。",),
        }

        def drain():
            self.drain()
            self.drain(True)

        def reviews(db):
            return [r for r in managed.suggestions(db, self.who, self.queue)["items"]
                    if r["trigger"] == "review"]

        def ledger(db):
            return list(map(tuple, db.execute("SELECT * FROM agent_ledger ORDER BY seq")))

        with patch("time.time", return_value=now):
            self.save("部署地点", expected["duplicate"][0])
            self.save("回执校验", expected["related"][0])
            self.save("端口配置", expected["conflict"][0])
            self.save("青枫项目的回归", expected["progress"][0],
                      record=dict(topic="青枫", stage="tested", branch="main", evidence="验证单 QA-307"))
            drain()
            with self.store.db() as db:
                initial = ledger(db)
                self.assertEqual(len(initial), 4)
                self.assertTrue(managed.handoffs(db, self.who))
        with patch("time.time", return_value=now + 3600):
            # Later reprints are each other's closest incremental matches.
            for title, copy, rule in (("运行节点", "蓝本甲", "duplicate"),
                                      ("琥珀报表字段规范", "蓝本乙", "related"),
                                      ("运行设置", "蓝本丙", "conflict")):
                self.save(title, expected[rule][1])
                self.save(copy, expected[rule][1])
            drain()
            with self.store.db() as db:
                self.assertFalse(reviews(db))
                before = list(map(tuple, db.execute("SELECT * FROM notes ORDER BY id")))

        with patch("time.time", return_value=now + 7 * 86400 + 1):
            with self.store.db() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM memory_work WHERE due<=?",
                                            (time.time(),)).fetchone()[0], 4)
            drain()
            with self.store.db() as db:
                items = reviews(db)
                jobs = {r[0] for r in db.execute("SELECT job FROM managed_tasks")}
                seen = []
                for row in items:
                    self.assertEqual((row["provider"], row["state"]), ("local", "pending"))
                    rule = "progress" if row["task"] == "progress" else row["route"]
                    seen.append(rule)
                    finding, = row["suggestions"]
                    self.assertCountEqual([e["quote"] for e in finding["evidence"]], expected[rule])
                    for ref in finding["evidence"]:
                        uid, rev = ref["note"], ref["revision"]
                        event = fixture.events.lookup(db, self.who, uid, rev)
                        self.assertEqual(event["id"], ref["event"])
                        self.assertEqual(fixture.events.read(db, self.who, event)["body"], ref["quote"])
                        if rule == "progress":
                            record = dossier.lookup(db, uid, rev)
                            self.assertEqual((record["stage"], record["certainty"], record["evidence"]),
                                             ("tested", "reported", "验证单 QA-307"))
                self.assertCountEqual(seen, expected.keys())
            drain()
            with self.store.db() as db:
                self.assertEqual({r[0] for r in db.execute("SELECT job FROM managed_tasks")}, jobs)
                self.assertCountEqual(reviews(db), items)
                self.assertEqual(list(map(tuple, db.execute("SELECT * FROM notes ORDER BY id"))),
                                 before)
                self.assertEqual(ledger(db), initial)
                self.assertEqual(self.call.call_count, 4)
