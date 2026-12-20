"""Isolated synthetic 0.7 lifecycle, graph and conflict tests."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import evolution as ev
from memory import Store, new_id
from test_store import Stub


NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)


def item(result, note):
    return next(i for i in result["items"] if i["id"] == note["id"])


def meta(stage="unknown", branch="main", topic="青枫", evidence="合成证据", **kw):
    return dict(topic=topic, branch=branch, stage=stage, evidence=evidence, **kw)


class EvolutionTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(home, Stub())
        self.actor = self.grant()
        self.clock = self.enterContext(patch("evolution._now", return_value=NOW))
        with self.store.db() as db:
            db.executescript(ev.SCHEMA)
            db.executescript(ev.SCHEMA)

    def grant(self, user="alice", project="test", access="studio", private=True):
        return self.store.auth(self.store.issue(user, project, "client", access, private))

    def save(self, body, title="测试", *, actor=None, age=0, old=None, **extra):
        data = dict(title=title, body=body, **extra)
        if old:
            data.update(id=old["id"], revision=old["revision"])
        with patch("memory.stamp", return_value=(NOW - timedelta(days=age)).isoformat()):
            return self.store.save(actor or self.actor, data)

    def run_op(self, op="overview", actor=None, **kw):
        with self.store.db(True) as db:
            return ev.handle(db, actor or self.actor, dict(op="evolution." + op, **kw))

    def weight(self, actor=None):
        with self.store.db() as db:
            return ev.hints(db, actor or self.actor)

    def adjacent(self, note, actor=None):
        with self.store.db() as db:
            return ev.neighbors(db, actor or self.actor, [note["id"]])

    def test_infer_and_protect(self):
        identity = self.save("我叫小蓝。", age=360)
        decision = self.save("临时方案已定", kind="decision", age=500)
        confirmed = self.save("已核验", record=meta("tested", certainty="confirmed"), age=150)
        pref = self.save("输出先给结论", kind="preference")
        project = self.save("项目建设", record=meta())
        event = self.save("周会", kind="event")
        session = self.save("仅本次使用竖版")
        view = self.run_op("scan")
        self.assertEqual([item(view, n)["layer"] for n in
                          (identity, decision, confirmed, pref, project, event, session)],
                         ["L0", "L1", "L2", "L1", "L2", "L3", "L4"])
        for note in (identity, decision, confirmed):
            self.assertTrue(item(view, note)["protected"])
            with self.assertRaises(ValueError):
                self.run_op("layer", id=note["id"], revision=1, layer="L4")
        self.assertNotIn("小蓝", json.dumps(view, ensure_ascii=False))
        self.assertEqual(view, self.run_op("scan"))

    def test_expiry_time_downweight_and_override(self):
        stale = self.save("项目状态", record=meta(), age=91)
        session = self.save("本次会话语气轻松", age=3)
        temp = self.save("临时排期", age=31)
        deadline = self.save("有效至 2026-12-16")
        view = self.run_op("scan")
        self.assertEqual(item(view, stale)["state"], "demoted")
        self.assertEqual(self.weight()[stale["id"]], 0.6)
        for note in (temp, session):
            self.assertEqual(item(view, note)["state"], "expired")
            self.assertEqual(self.weight()[note["id"]], 0)
        self.assertEqual(item(view, deadline)["state"], "active")
        self.clock.return_value = NOW.replace(hour=16)
        expired = self.run_op("scan")
        self.assertEqual(item(expired, deadline)["state"], "expired")
        action = next(h["id"] for h in expired["history"] if h["note"] == deadline["id"])
        self.run_op("undo", id=action)
        self.assertEqual(item(self.run_op("scan"), deadline)["state"], "active")
        self.assertGreater(self.weight()[deadline["id"]], 0)
        with self.assertRaises(ValueError):
            self.run_op("undo", id=action)
        self.assertEqual(self.store.read(self.actor, temp["id"])["status"], "active")

    def test_usage_promotion_exact_revision_distinct_days(self):
        note = self.save("查询说明", age=40)

        def hit(days, revision=1, user="alice"):
            with self.store.db(True) as db:
                db.execute("INSERT INTO calls VALUES(?,?,?,?,?,?,?)",
                           (new_id(), "test", user, "client", (NOW - timedelta(days=days)).isoformat(),
                            "hash", json.dumps([dict(id=note["id"], revision=revision)])))
        for day in (1, 1, 2, 31):
            hit(day)
        hit(3, 2)
        hit(4, user="bob")
        self.assertEqual(item(self.run_op("scan"), note)["layer"], "L2")
        hit(3)
        view = self.run_op("scan")
        self.assertEqual(item(view, note)["layer"], "L1")
        self.assertGreater(self.weight()[note["id"]], 1)
        self.assertEqual(len(self.run_op("scan")["history"]), 1)
        self.clock.return_value += timedelta(days=31)
        self.assertEqual(item(self.run_op("scan"), note)["layer"], "L2")

    def test_layer_head_revision_and_rollback(self):
        n = self.save("通用说明")
        first = self.run_op("layer", id=n["id"], revision=1, layer="L1")["action"]
        second = self.run_op("layer", id=n["id"], revision=1, layer="L0")["action"]
        with self.assertRaises(ValueError):
            self.run_op("undo", id=first)
        self.assertEqual(item(self.run_op("undo", id=second), n)["layer"], "L1")
        self.save("本人改稿", old=n)
        self.assertNotIn(n["id"], self.weight())
        with self.assertRaises(ValueError):
            self.run_op("undo", id=first)
        with self.assertRaises(ValueError):
            self.run_op("layer", id=n["id"], revision=1, layer="L2")
        with self.assertRaises(RuntimeError), self.store.db(True) as db:
            ev.handle(db, self.actor, dict(op="evolution.layer", id=n["id"], revision=2, layer="L4"))
            raise RuntimeError
        self.assertNotIn(n["id"], self.weight())

    def test_graph_levels_impact_and_revision_filter(self):
        base = self.save("可用接口", "账本")
        client = self.save("接入新接口", "查询页", related=[base["id"]])
        report = self.save("依赖《查询页》", "报告")
        self.save("不依赖《查询页》", "独立报告")
        tail = self.save("引用报告内容", "周报", related=[report["id"]])
        view = self.run_op("scan")
        self.assertEqual({(e["kind"], e["status"]) for e in view["edges"]},
                         {("related", "explicit"), ("depends_on", "inferred")})
        impact = self.run_op("impact", id=base["id"])
        self.assertEqual([(r["id"], r["needs_review"]) for r in impact["impacts"]],
                         [(client["id"], False), (report["id"], True), (tail["id"], True)])
        self.assertEqual(self.adjacent(client), [base["id"]])
        self.assertEqual(self.adjacent(base, self.grant(access="read")), [client["id"]])
        self.save("新接口", old=base)
        self.assertEqual(self.adjacent(client), [])
        self.save("归档", old=client, status="archived")
        self.assertFalse(self.run_op("impact", id=base["id"])["impacts"])

    def test_no_cross_stage_group_or_guess(self):
        self.save("网关端口为8000", record=meta("decided"))
        self.save("网关端口为9000", record=meta("tested"))
        self.save("网关端口为7000", record=meta("released"))
        self.save("网关端口为7001", record=meta("decided", "other"))
        self.save("网关端口为7002", record=meta("decided", topic="其他"))
        self.save("网关端口为8000")
        self.save("网关端口为9000？")
        self.save("建议网关端口为9001")
        self.save("网关响应很快")
        view = self.run_op("scan")
        self.assertEqual(view["conflicts"], [])
        self.assertIn("stage_context", {e["kind"] for e in view["edges"]})
        self.assertIn("same_evidence", {e["kind"] for e in view["edges"]})
        self.assertTrue(all(e["status"] == "inferred" for e in view["edges"]))

    def test_confirm_replacement_chain_and_reverse_undo(self):
        a = self.save("网关端口为8000", kind="decision", age=3)
        b = self.save("网关端口为9000", kind="decision", age=2)
        conflict, = self.run_op("scan")["conflicts"]
        self.assertTrue(all(v > 0 for v in self.weight().values()))
        with self.assertRaises(ValueError):
            self.run_op("resolve", id=conflict["id"], winner=new_id())
        first = self.run_op("resolve", id=conflict["id"], winner=b["id"])
        self.assertEqual(item(first, a)["successor"], b["id"])
        self.assertEqual(self.weight()[a["id"]], 0)
        c = self.save("网关端口为6000", kind="decision")
        other, = self.run_op()["conflicts"]
        second = self.run_op("resolve", id=other["id"], winner=c["id"])
        self.assertEqual(len([e for e in second["edges"] if e["kind"] == "supersedes"]), 2)
        self.assertEqual(self.weight()[b["id"]], 0)
        with self.assertRaises(ValueError):
            self.run_op("undo", id=first["action"])
        self.run_op("undo", id=second["action"])
        self.run_op("undo", id=first["action"])
        self.assertTrue(all(v > 0 for v in self.weight().values()))
        self.assertEqual(self.store.read(self.actor, a["id"])["revision"], 1)

    def test_stale_conflict_and_idempotent_race(self):
        a = self.save("缓存已开启")
        b = self.save("缓存关闭")
        conflict, = self.run_op()["conflicts"]
        self.save("缓存禁用", old=b)
        with self.assertRaises(ValueError):
            self.run_op("resolve", id=conflict["id"], winner=a["id"])
        fresh, = self.run_op()["conflicts"]

        def resolve(_):
            try:
                return self.run_op("resolve", id=fresh["id"], winner=a["id"])["action"]
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = [v for v in pool.map(resolve, range(4)) if v]
        self.assertEqual(len(ids), 1)
        self.save("改稿", old=a)
        self.assertNotEqual(self.weight().get(b["id"], 1), 0)
        with self.assertRaises(ValueError):
            self.run_op("undo", id=ids[0])

    def test_private_authority_isolation_and_bad_inputs(self):
        mine = self.save("本人笔记")
        for other in (self.grant("bob"), self.grant(project="elsewhere")):
            n = self.save("另一空间", actor=other)
            self.run_op("scan", actor=other)
            with self.assertRaises(ValueError):
                self.run_op("impact", id=n["id"])
        for opts in (dict(status="draft"), dict(status="archived"), dict(scope="shared")):
            self.save("不可见", **opts)
        self.assertEqual([i["id"] for i in self.run_op("scan")["items"]], [mine["id"]])
        for actor in (self.grant(access="read"), self.grant(private=False)):
            with self.assertRaises(PermissionError):
                self.run_op("scan", actor=actor)
        self.assertEqual(self.weight(self.grant(private=False)), {})
        for op, data in (("overview", dict(owner="bob")), ("layer", dict(id=mine["id"], revision=True,
                          layer="L0")), ("layer", dict(id=mine["id"], revision=1, layer="L5")),
                         ("resolve", {}), ("undo", dict(id="")), ("random", {})):
            with self.assertRaises(ValueError):
                self.run_op(op, **data)
        with self.store.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (self.actor["id"],))
        with self.assertRaises(PermissionError):
            self.run_op("scan")

    def test_manual_core_lock_and_stale_conflict(self):
        first = self.save("组件版本为1.0")
        second = self.save("组件版本为2.0")
        conflict, = self.run_op("scan")["conflicts"]
        view = self.run_op("layer", id=first["id"], revision=1, layer="L0")
        self.assertFalse(view["conflicts"])
        with self.assertRaises(ValueError):
            self.run_op("resolve", id=conflict["id"], winner=second["id"])
        self.assertEqual(len(self.run_op("undo", id=view["action"])["conflicts"]), 1)

    def test_valid_window_between_scans_and_protected_decision(self):
        body = "生效日期：2026-12-17。有效至 2026-12-18"
        note = self.save(body)
        protected = self.save(body, kind="decision")
        view = self.run_op("scan")
        self.assertEqual(item(view, note)["state"], "pending")
        self.assertEqual(self.weight()[note["id"]], 0)
        self.clock.return_value = NOW.replace(hour=16)
        self.assertGreater(self.weight()[note["id"]], 0)
        self.assertEqual(item(self.run_op("scan"), note)["state"], "active")
        self.clock.return_value += timedelta(days=2)
        self.assertEqual(self.weight()[note["id"]], 0)
        self.assertGreater(self.weight()[protected["id"]], 0)
        self.assertEqual(item(self.run_op(), note)["state"], "expired")

    def test_inferred_replacement_never_disables_and_no_ambiguous_reference(self):
        original = self.save("原版说明", "原方案")
        replacement = self.save("替代《原方案》", "新方案")
        result = self.run_op("scan")
        edge, = result["edges"]
        self.assertEqual(edge["kind"], "possible_replacement")
        self.assertEqual(edge["trust"], "unverified")
        self.assertEqual(self.adjacent(replacement), [])
        self.assertGreater(self.weight()[original["id"]], 0)
        with self.assertRaises(ValueError):
            self.run_op("resolve", id=edge["id"], winner=replacement["id"])
        self.save("另一版说明", "原方案")
        self.assertFalse(self.run_op("scan")["edges"])

    def test_no_sensitive_material_in_projection_and_member_cleanup(self):
        root = self.save("本地测试正文不应持久化", "测试资料")
        self.save("普通关联", related=[root["id"]])
        self.save("recall-key://synthetic")
        view = self.run_op("scan")
        self.assertEqual(len(view["items"]), 2)
        self.run_op("layer", id=root["id"], revision=1, layer="L1")
        with self.store.db(True) as db:
            tables = ("evolution_life", "evolution_edges", "evolution_events")
            for table in tables:
                values = [dict(r) for r in db.execute("SELECT * FROM " + table)]
                self.assertTrue(values)
                self.assertNotIn("本地测试正文", json.dumps(values, ensure_ascii=False))
            db.execute("DELETE FROM members WHERE project='test' AND user='alice'")
            for table in tables:
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)

    def topic_edges(self, result=None):
        if result is None:
            result = self.run_op("scan")
        return [e for e in result["edges"] if e["kind"] == "same_topic"]

    def test_imported_titles_suggest_only_reviewable_topics(self):
        pairs = [
            ("2026-06-01 · SkyPilot 窗口修复", "skypilot 同步适配"),
            ("青枫排班系统导入", "青枫排班冲突复核"),
            ("【星河远航】准备材料", "《星河远航》归档总结"),
            ("Luma Watch 5 续航表现", "Luma Watch新固件"),
            ("Aurora 部署配置", "Aurora 客户端回归"),
            ("XY900 配对", "XY900 固件升级"),
        ]
        expected = set()
        for i, pair in enumerate(pairs):
            expected.add(frozenset(self.save(f"样本 {i} 第 {j} 条", title)["id"]
                                   for j, title in enumerate(pair)))
        view = self.run_op("scan")
        edges = self.topic_edges(view)
        self.assertEqual({frozenset((e["source"], e["target"])) for e in edges}, expected)
        self.assertEqual(len(edges), len(pairs))
        self.assertEqual(view["conflicts"], [])
        self.assertEqual(view, self.run_op("scan"))
        for edge in edges:
            self.assertEqual((edge["status"], edge["trust"]), ("inferred", "unverified"))
            self.assertIn("待核对", edge["evidence"])
            self.assertEqual(self.adjacent({"id": edge["target"]}), [])
            impact = self.run_op("impact", id=edge["target"])
            self.assertFalse(impact["impacts"])
            with self.assertRaises(ValueError):
                self.run_op("resolve", id=edge["id"], winner=edge["target"])
        with self.store.db() as db:
            audit = json.dumps([dict(r) for r in db.execute("SELECT * FROM evolution_edges")],
                               ensure_ascii=False).casefold()
            for text in ("skypilot", "青枫", "aurora", "星河远航", "xy900", "样本"):
                self.assertNotIn(text, audit)

    def test_generic_headings_dates_and_private_or_personal_context(self):
        for i, title in enumerate((
            "2026-12-16 项目计划", "2026-12-16 项目计划更新", "【系统维护】进度", "【系统维护】复盘",
            "Mac 安装升级 build-102", "Mac 更新配置 build-102", "GitHub 部署测试", "GitHub 发布回归",
            "用户 Alice 完成安装", "用户 Alice 提交更新", "mem_12345 记录", "mem_12345 测试",
        )):
            self.save(f"日常事项 {i}", title)
        self.save("常规说明", "LightBoard 安装")
        self.save("该记录仅本地", "LightBoard 迁移")
        self.save("我的姓名是合成名", "LightBoard 介绍")
        self.save("归属尚待核实", "LightBoard 交付")
        self.save("产品经理", "LightBoard 用户", kind="entity")
        self.save("使用偏好", "LightBoard 样式", kind="preference")
        lock = self.save("重要事项", "LightBoard 发布")
        self.run_op("layer", id=lock["id"], revision=1, layer="L0")
        self.assertEqual(self.topic_edges(), [])

    def test_topic_scope_branch_and_edited_or_withdrawn_sources(self):
        primary = self.save("甲", "CloudFox 安装", record=meta(evidence="第一份"))
        self.save("乙", "CloudFox 升级", record=meta(branch="Main", evidence="第二份"))
        self.save("丙", "CloudFox 发布", record=meta(topic="绿杉", evidence="第三份"))
        self.save("丁", "CloudFox 交付", actor=self.grant("bob"))
        self.save("戊", "CloudFox 配置", actor=self.grant(project="other"))
        self.save("己", "CloudFox 开始")
        self.save("庚", "CloudFox feature/alpha")
        self.save("辛", "CloudFox feature/beta")
        self.save("分支：release/next", "CloudFox 发布")
        self.save("壬", "CloudFox 分支:dev", record=meta(evidence="第四份"))
        self.assertEqual(self.topic_edges(), [])
        same = self.save("癸", "CloudFox main 分支", record=meta(evidence="第五份"))
        edge, = self.topic_edges()
        self.assertEqual({edge["source"], edge["target"]}, {primary["id"], same["id"]})
        self.save("已撤回", "CloudFox main 分支", old=same, status="archived")
        self.assertEqual(self.topic_edges(self.run_op()), [])
        self.assertEqual(self.topic_edges(), [])

    def test_topic_bounded_degree_no_self_pairs_and_stronger_evidence_wins(self):
        from collections import Counter

        for i in range(36):
            self.save(f"第{i}项材料", f"SkyBoard SkyBoard 安装 PolarDesk{i % 4} 版本复核")
        edges = self.topic_edges()
        counts = Counter(i for e in edges for i in (e["source"], e["target"]))
        self.assertEqual(len(counts), 36)
        self.assertLessEqual(max(counts.values()), 3)
        self.assertTrue(all(e["source"] != e["target"] for e in edges))
        self.assertEqual(len(edges), len({frozenset((e["source"], e["target"])) for e in edges}))
        first = self.save("明确引用", "LakeNotes 开发")
        self.save("保留原始关系", "LakeNotes 回归", related=[first["id"]])
        self.assertEqual(self.topic_edges(), edges)
