"""Synthetic private spaces only, no model or host access."""
from unittest.mock import patch

import project_discovery as discovery
from test_project_discovery import DiscoveryFixture


class PausedDiscovery(DiscoveryFixture):
    def setUp(self):
        super().setUp()
        with self.s.db(True) as db:
            # Mimic the policy columns on a standalone pre-2.0 Store.
            db.execute("""CREATE TABLE IF NOT EXISTS automation_modes(
                project TEXT,owner TEXT,mode TEXT,generation INTEGER,
                providers TEXT,sources TEXT,updated TEXT, PRIMARY KEY(project,owner))""")
            db.executemany("INSERT INTO discovery_spaces VALUES('space',?)", [("a",),("b",)])
        self.put("松涛项目已完成设计")
        self.put("雨燕项目已完成设计", self.other)

    def mode(self, value, generation):
        with self.s.db(True) as db:
            db.execute("""INSERT OR REPLACE INTO automation_modes
                (project,owner,mode,generation,providers,sources,updated)
                VALUES('space','a',?,?,'{}','{}','')""", (value, generation))

    def test_pause_before_read_and_before_commit(self):
        self.mode("paused", 1)
        with patch.object(discovery, "extract", wraps=discovery.extract) as extract:
            self.assertEqual(discovery.tick(self.s), 1)
            self.assertEqual([c.args[0]["owner"] for c in extract.call_args_list], ["b"])
        self.mode("local", 2)
        original = discovery.extract

        def pause(row):
            self.mode("paused", 3)
            return original(row)

        with patch.object(discovery, "extract", side_effect=pause):
            self.assertEqual(discovery.tick(self.s), 0)
        self.assertEqual(self.view()["groups"], [])
        self.mode("local", 4)

        def resume(row):
            self.mode("paused", 5)
            self.mode("local", 6)
            return original(row)

        with patch.object(discovery, "extract", side_effect=resume):
            self.assertEqual(discovery.tick(self.s), 0)
        self.assertEqual(discovery.tick(self.s), 1)
        self.assertEqual(discovery.tick(self.s), 0)


class ProtectedRevision(DiscoveryFixture):
    def test_manual_lock_is_revision_bound(self):
        import evolution

        decision = self.put("试运行安排", kind="decision")
        identity = self.put("个人档案", body="我叫小川。")
        who = ("space", "a")
        uid = decision["id"]
        with self.s.db(True) as db:
            self.assertFalse(evolution.auto_locked(db, who, uid, 1))
            self.assertTrue(evolution.auto_locked(db, who, identity["id"], 1))
            self.assertTrue(evolution.auto_locked(db, ("space", "b"), uid, 1))
            evolution.handle(db, self.admin, dict(op="evolution.layer", id=uid, revision=1, layer="L0"))
            self.assertTrue(evolution.auto_locked(db, who, uid, 1))
        self.put("人工重写", id=uid, revision=1)
        with self.s.db() as db:
            self.assertTrue(evolution.auto_locked(db, who, uid, 1))
            self.assertFalse(evolution.auto_locked(db, who, uid, 2))


class ProjectStages(DiscoveryFixture):
    def evidence(self, topic="青枫", branch="", actor=None):
        with self.s.db() as db:
            db.execute("BEGIN")
            return discovery.evidence(db, actor or self.reader, self.s.encoder, topic, branch=branch)

    def test_one_assertion_is_not_project_approval_or_deployment(self):
        self.change("enable")
        row = self.put("青枫项目的试运行位置", body="青枫项目的试运行位置为甲机", kind="decision")
        self.put("周报的默认语言", body="周报的默认语言为中文", kind="preference")
        self.put("银湾项目先在北区试点", body="如果通过测试才在北区试点。", kind="decision")
        self.put("林海项目的交接", body="我确认林海项目先在北区试点。", kind="decision")
        self.put("雾松项目的建议", body="助手建议雾松项目先在南区试点。", kind="decision")
        discovery.tick(self.s)
        self.assertFalse(self.evidence("银湾")["items"])
        self.assertFalse(self.evidence("雾松")["items"])
        self.assertFalse(self.evidence(actor=self.other)["items"])
        self.assertEqual(self.evidence("林海")["items"][0]["stage"], "decided")
        self.assertEqual(sum(g["active"] for g in self.view()["groups"]), 0)
        data = self.evidence()
        self.assertEqual((data["release"], data["release_note"]), ("unknown", "尚无上线证据"))
        self.assertEqual([r["id"] for r in data["stages"]["decided"]], [row["id"]])
        with self.s.db() as db:
            for cue, expected in (("继续青枫", "青枫"), ("继续青枫与林海", ""), ("继续这个项目", None)):
                self.assertEqual(discovery.resolve(db, self.reader, self.s.encoder, cue), expected)
            self.assertEqual(discovery.resume(db, self.reader, self.s.encoder, "继续青枫"), {row["id"]})
        self.change("reject", [row["id"]])
        self.assertFalse(self.evidence()["items"])
        self.change("reset", [row["id"]])
        self.assertEqual(len(self.evidence()["items"]), 1)
        self.put("青枫项目的试运行位置", id=row["id"], revision=1, body="青枫项目的试运行位置为乙机", kind="decision")
        self.assertFalse(self.evidence()["items"])
        discovery.tick(self.s)
        current, = self.evidence()["items"]
        self.assertEqual((current["revision"], current["evidence"]), (2, "青枫项目的试运行位置为乙机"))

    def test_branch_and_evidence_isolation(self):
        for stage, body in (("decided", "已决定先做小范围试点"), ("implemented", "已完成开发"),
                            ("tested", "测试已通过，尚未上线"), ("accepted", "已通过验收")):
            self.put(stage, body=body, record=dict(topic="青枫", branch="work", stage=stage, evidence=body))
        prod = self.put("交付回执", body="生产发布成功", record=dict(topic="青枫", branch="main",
                         stage="released", certainty="confirmed", evidence="生产回执 238"))
        self.assertFalse(self.evidence()["items"])
        self.assertFalse(self.evidence(branch="Work")["items"])
        self.put("错误分支", body="分支 dev 已发布", record=dict(topic="青枫", branch="work",
                 stage="released", evidence="正式发布回执"))
        self.put("错误阶段", body="回归测试通过", record=dict(topic="青枫", branch="work",
                 stage="released", evidence="测试报告"))
        self.assertEqual(self.evidence(branch="main")["release"], "confirmed")
        view = self.evidence(branch="work")
        self.assertEqual(view["release"], "unknown")
        self.assertEqual({r["stage"] for r in view["items"]}, {"decided", "implemented", "tested", "accepted"})
        self.put("交付回执", id=prod["id"], revision=1, body="已撤销生产发布，回滚。",
                 record=dict(topic="青枫", branch="main", stage="released", evidence="撤销生产发布"))
        self.assertEqual(self.evidence(branch="main")["release"], "unknown")


class ProjectLinks(DiscoveryFixture):
    def links(self):
        return {link["id"]: link for g in self.view()["groups"] for link in g["links"]}

    def test_alias_time_gap_exclusion_and_stale_source(self):
        self.change("enable")
        with patch("memory.stamp", return_value="2025-02-14T00:00:00+00:00"):
            old = self.put("林海项目", body="林海项目简称木舟，构建标识 oar-kit。")
        alias = self.put("木舟回归", body="本轮执行了十条回归，尚未上线。")
        code = self.put("验收准备", body="请核对 oar_kit 的测试日志。")
        anonymous = self.put("回溯", body="记录功能设计依据。", related=[old["id"]])
        skip = [
            self.put("木舟不是项目一部分", body="该材料与木舟无关。"),
            self.put("日常设置", body="木舟默认偏好为英文", kind="preference"),
            self.put("木舟工作项", body="分支 main 的工作项。"),
            self.put("木舟计划", body="木舟的年度总结。", actor=self.other),
        ]
        discovery.tick(self.s)
        links = self.links()
        for row in (alias, code, anonymous):
            link = links[row["id"]]
            self.assertEqual((link["state"], link["direct"]), ("pending", ""))
            self.assertEqual(link["support"]["id"], old["id"])
            self.assertTrue(link["support"]["updated"].startswith("2025"))
        for row in skip:
            self.assertNotIn(row["id"], links)
        with self.s.db() as db:
            self.assertIsNone(discovery.resolve(db, self.reader, self.s.encoder, "继续木舟"))
        self.change("accept", [alias["id"]])
        self.change("reject", [code["id"]])
        self.put("验收计划", body="需要再次核对 oar-kit 的测试记录。", id=code["id"], revision=1)
        discovery.tick(self.s)
        self.assertEqual(self.links()[code["id"]]["state"], "reject")
        self.assertEqual(self.links()[alias["id"]]["state"], "accept")
        with self.s.db() as db:
            self.assertEqual(discovery.resume(db, self.reader, self.s.encoder, "继续林海"), {alias["id"]})
            self.assertEqual(discovery.resolve(db, self.reader, self.s.encoder, "继续木舟"), "林海")
        self.put("林海项目", body="林海项目简称木舟，构建标识 oar-kit。已修改。",
                 id=old["id"], revision=1)
        self.assertNotIn(alias["id"], self.links())
        discovery.tick(self.s)
        self.assertEqual(self.links()[alias["id"]]["state"], "pending")
        with self.s.db() as db:
            self.assertIsNone(discovery.resolve(db, self.reader, self.s.encoder, "继续木舟"))
        self.change("reject", [old["id"]])
        self.assertNotIn(alias["id"], self.links())

    def test_two_matching_projects_do_not_assign_ambiguous_evidence(self):
        self.change("enable")
        for project in ("白榆", "碧溪"):
            self.put(project + "项目", body=project + "项目代号岩石。")
        ambiguous = self.put("岩石测试", body="只留存无归属记录。")
        discovery.tick(self.s)
        self.assertNotIn(ambiguous["id"], self.links())


class IndependentClaims(DiscoveryFixture):
    def op(self, op, **kw):
        import evolution

        with self.s.db(True) as db:
            return evolution.handle(db, self.admin, dict(op="evolution." + op, **kw))

    def test_a_denial_is_target_specific_and_undo_cannot_overwrite_an_edit(self):
        self.change("enable")
        primary = self.put("星云项目的试运行位置", body="我确认星云项目先在北区试运行。", kind="decision")
        denial = self.put("星云项目的补充说明", body="星云项目不在北区试运行。", kind="decision")
        discovery.tick(self.s)
        edge, = self.op("scan")["conflicts"]
        self.assertEqual({edge["left"], edge["right"]}, {primary["id"], denial["id"]})
        with self.s.db() as db:
            self.assertFalse(discovery.evidence(db, self.reader, self.s.encoder, "星云")["items"])
        receipt = self.op("resolve", id=edge["id"], winner=denial["id"])
        self.put("星云项目的试运行位置", body="星云项目的试运行位置为南区", kind="decision",
                 id=primary["id"], revision=1)
        with self.assertRaises(ValueError):
            self.op("undo", id=receipt["action"])
        self.assertFalse(self.op("scan")["conflicts"])
        discovery.tick(self.s)
        with self.s.db() as db:
            item, = discovery.evidence(db, self.reader, self.s.encoder, "星云")["items"]
            self.assertEqual(item["revision"], 2)

    def test_preference_scope_stays_independent_of_projects_and_counts(self):
        primary = self.put("输出周报", body="以后默认用中文输出周报。", kind="preference")
        self.put("输出日报", body="日报的默认语言为英文", kind="preference")
        self.put("另一项目", body="周报的默认语言为英文", kind="preference", record=dict(topic="霜林"))
        self.put("仅作建议", body="建议使用英文写周报", kind="preference")
        self.put("两种语言", body="周报的默认语言为英文或中文", kind="preference")
        self.assertEqual(self.op("scan")["conflicts"], [])
        other = self.put("另一个偏好", body="周报的默认语言为英文。", kind="preference")
        edge, = self.op("scan")["conflicts"]
        self.assertEqual({edge["left"], edge["right"]}, {primary["id"], other["id"]})
        self.op("resolve", id=edge["id"], winner=primary["id"])
        self.assertEqual(self.op("scan")["conflicts"], [])

    def test_subject_and_phase_are_required_for_opposite_release_claims(self):
        self.put("记录一", body="星云项目已发布。", kind="fact")
        self.put("记录二", body="星云项目未通过测试。", kind="fact")
        self.put("记录三", body="另一项目未上线。", kind="fact")
        self.put("记录四", body="如果星云项目已上线，需要记录。", kind="fact")
        self.assertFalse(self.op("scan")["conflicts"])
        self.put("记录五", body="星云项目尚未上线。", kind="fact")
        self.assertEqual(len(self.op("scan")["conflicts"]), 1)


class LocalPolicy(DiscoveryFixture):
    def test_local_classification_and_manual_read_are_not_auto_injection(self):
        self.change("enable")
        decision = self.put("海棠项目的试点安排", body="我确认海棠项目先在北区试点。", kind="decision")
        with self.s.db(True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS agent_private(project TEXT,owner TEXT,note TEXT)")
            db.execute("INSERT INTO agent_private VALUES('space','a',?)", (decision["id"],))
        self.assertEqual(discovery.tick(self.s), 1)
        self.assertEqual(self.s.read(self.reader, decision["id"])["body"], decision["body"])
        self.assertFalse(self.view()["groups"])
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT topic FROM discovery_index").fetchone()[0], "海棠")
            data = discovery.evidence(db, self.reader, self.s.encoder, "海棠")
            self.assertFalse(data["items"])
            self.assertFalse(list(discovery.context(db, self.reader, self.s.encoder, "海棠")))


class BranchTag(DiscoveryFixture):
    def test_whole_suffix_is_case_sensitive_and_cannot_override_body(self):
        import project_evidence

        for branch in ("dev/A", "dev/a", "改进/工作流甲", "feature/中文乙"):
            row = dict(title="星云项目 · 分支 " + branch, body="星云项目回归通过。", client="Codex")
            self.assertEqual(discovery.extract(row)[:2], ("星云", 3))
            self.assertEqual(project_evidence.branch_of(row), branch)
            self.assertEqual(project_evidence.branch_of(dict(row, body="分支 " + branch + " 通过测试。")), branch)
            for other in ("分支 qa 的测试通过。", "分支 试验备选 已发布。", "分支尚待核实。"):
                self.assertIsNone(project_evidence.branch_of(dict(row, body=other)))

    def test_plain_titles_keep_ordinary_claims_and_preferences_on_their_branch(self):
        import evolution
        import project_evidence

        def graph():
            with self.s.db(True) as db:
                return evolution.handle(db, self.admin, {"op": "evolution.scan"})["edges"]

        def decision(branch, host, **kw):
            return self.put("青枫项目的试运行位置 · 分支 " + branch,
                            body="青枫项目的试运行位置为" + host, kind="decision", **kw)

        body = "青枫项目在 dev/A 分支测试通过"
        self.assertEqual(project_evidence.branch_of(dict(title=body + " · 分支 dev/A", body=body)), "dev/A")
        self.assertIsNone(project_evidence.branch_of(dict(title=body + " · 分支 dev/a", body=body)))
        upper = decision("dev/A", "甲机")
        decision("dev/a", "甲机")
        self.assertEqual(graph(), [])
        decision("dev/A", "乙机", id=upper["id"], revision=1)
        self.put("输出 · 分支 dev/A", body="默认用中文输出周报。", kind="preference")
        self.put("输出 · 分支 dev/a", body="默认用英文输出周报。", kind="preference")
        self.put("青枫项目不明 · 分支 dev/A", body="分支 dev/a 的另一条说明。")
        self.assertEqual(graph(), [])
        same = decision("dev/A", "甲机")
        edges = graph()
        self.assertTrue(any(e["kind"] == "conflict" for e in edges))
        self.assertTrue(all({e["source"], e["target"]} == {same["id"], upper["id"]} for e in edges))
