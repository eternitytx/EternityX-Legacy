"""Only synthetic, already-authorized cards. No store or model access."""
from copy import deepcopy
from unittest import TestCase

from astra_projects import discover, discover_with_candidates, project_candidates
from curator_dossiers import project_profiles
from test_astra_projects import doc, project, snapshot
from test_curator_graph_v24 import card


def source(uid, text, **overrides):
    return doc(uid, text, "", title="资料", **overrides)


class ProjectIdentity(TestCase):
    def setUp(self):
        self.anchor = source("a", "青枫平台（英文名 Jade-Bridge-Core）的目标是减少重复填写。", role="决策")
        self.live = source("b", "青枫平台已实现批量导入。", day=5)
        self.alias = source("c", "JADE-Bridge-Core 回归通过，尚未上线。", day=8)

    def test_compound_alias_confirmation_requires_an_independent_pair(self):
        clue = discover(*snapshot(self.anchor, self.alias))["c"]
        self.assertEqual((clue["state"], clue["supports"]), ("candidate", ["a"]))
        cards, plans = snapshot(self.alias, self.anchor, self.live)
        before = deepcopy((cards, plans))
        links, choices = discover_with_candidates(cards, plans)
        self.assertEqual((cards, plans), before)
        self.assertFalse(choices)
        self.assertEqual(set(links), {"a", "b", "c"})
        self.assertTrue(all(r["state"] == "linked" and r["name"] == "青枫平台" for r in links.values()))
        self.assertEqual(links["c"]["supports"], ["a", "b"])
        self.assertEqual(links["c"]["basis"], dict(kind="alias", signals=["测试"], refs=[
            dict(id=uid, revision=1) for uid in ("c", "a", "b")]))
        self.assertEqual(links, discover(dict(reversed(list(cards.items()))), plans))
        self.assertNotIn("Jade-Bridge-Core", str(links))
        self.alias["astra"]["origin_id"] = self.live["astra"]["origin_id"]
        self.assertEqual(discover(cards, plans)["c"]["state"], "candidate")

    def test_two_real_owners_of_an_alias_are_unresolved(self):
        other = source("d", "红叶平台（Jade-Bridge-Core）的目标是自动核对账单。")
        cards, plans = snapshot(self.anchor, self.live, self.alias, other)
        links, choices = discover_with_candidates(cards, plans)
        self.assertEqual(set(links), {"a", "b"})
        self.assertEqual(choices, project_candidates(cards, plans))
        self.assertEqual({(r["name"], r["supports"][0]) for r in choices["c"]},
                         {("青枫平台", "a"), ("红叶平台", "d")})
        self.assertTrue(all(r["state"] == "candidate" and r["basis"]["kind"] == "ambiguous"
                            for r in choices["c"]))
        for prop in (dict(locked=True), dict(branch="dev"), dict(decision="reject"), dict(excluded=True)):
            data = snapshot(self.anchor, self.live, self.alias, dict(other, **prop))
            self.assertFalse(project_candidates(*data))
            self.assertEqual(discover(*data)["c"]["name"], "青枫平台")
        other["event"]["owner"] = "two"
        self.assertFalse(project_candidates(cards, plans))

    def test_english_compound_anchors_and_literal_chinese_alias(self):
        anchor = source("a", "Cedar River Desk (also known as 枫湾工作台) aims to simplify orders.")
        change = source("b", "Cedar River Desk implemented ticket import.")
        probe = source("c", "枫湾工作台已通过测试。")
        links = discover(*snapshot(anchor, change, probe))
        self.assertEqual({(r["name"], r["state"]) for r in links.values()},
                         {("Cedar River Desk", "linked")})
        self.assertEqual(links["c"]["basis"]["kind"], "alias")
        self.assertFalse(discover(*snapshot(anchor, source("d", "Cedar River Studio implemented import."))))

    def test_subflow_without_a_project_name_and_without_model_labels(self):
        anchor = source("a", "青枫平台的子流程「晨星巡检」目标是减少登记错误。")
        task = source("c", "晨星巡检已完成抽检和报告导出。")
        vague = source("d", "抽检和报告导出都要保留批次。", project_hint="青枫平台")
        links = discover(*snapshot(anchor, self.live, task, vague))
        self.assertEqual(set(links), {"a", "b", "c"})
        self.assertEqual((links["c"]["basis"]["kind"], links["c"]["name"]), ("subflow", "青枫平台"))
        profile, = project(*snapshot(anchor, self.live, task))
        self.assertEqual({r["label"] for r in profile["workstreams"]}, {"资料收集", "质检", "交付物"})
        self.assertFalse(profile["aliases"])
        self.assertNotIn("晨星巡检", str(profile))
        self.assertIn("历史子流程线索", {r["label"] for r in profile["fields"]})
        a = source("x", "月度入场复盘的目标是减少排队时间。")
        b = source("y", "已完成月度入场复盘的检票流程改造。")
        self.assertEqual(discover(*snapshot(a, b))["x"]["state"], "linked")

    def test_no_prefix_suffix_file_or_repository_normalization_vote(self):
        for word in ("Jade-Bridge-Core-Tools", "Jade_Bridge_Core", "JadeBridgeCore", "Jade-Bridge",
                     "Jade-Bridge-Core.md", "org/Jade-Bridge-Core", "--Jade-Bridge-Core", "pkg.Jade-Bridge-Core",
                     "－－Jade-Bridge-Core", "org／Jade-Bridge-Core", "Jade-Bridge-Core－Tools"):
            other = source("x", word + " 已实现培训接口。", project_hint="Jade-Bridge-Core")
            self.assertNotIn("x", discover(*snapshot(self.anchor, self.live, other)), word)
        for word in ("api-client", "front-end", "data-processing", "node_modules", "build-v100",
                     "lib/runtime-tools", "Jade-Bridge-Core.py", "--jade-bridge-core"):
            a = source("x", word + " 的目标是复核工单。")
            b = source("y", word + " 已实现培训接口。")
            self.assertFalse(discover(*snapshot(a, b)), word)
        for word in ("青枫平台客户端", "青枫工作台", "青枫服务端"):
            other = source("x", word + "已实现培训接口。", project_hint="青枫平台")
            self.assertFalse(discover(*snapshot(self.anchor, other)), word)

    def test_coincident_words_and_an_analysis_hint_do_not_establish_identity(self):
        a = source("x", "目标是将海棠模板用于调查问卷。", project_hint="海棠模板")
        b = source("y", "已实现海棠模板的导出。", project_hint="海棠模板")
        self.assertFalse(discover(*snapshot(a, b)))

    def test_cross_client_replay_bridge_is_one_source(self):
        a = source("a", "海棠平台目标是减少重复录入。")
        b = source("b", "海棠平台已实现批量导入。", origin_id=a["astra"]["origin_id"])
        c = source("c", "海棠平台回归通过。")
        c["event"]["source_event"] = b["event"]["id"]
        cards, plans = snapshot(a, b, c)
        self.assertFalse(any(p["state"] == "linked" for p in discover(cards, plans).values()))
        for plan in plans.values():
            plan["project"] = dict(name="海棠平台", state="linked")
        profile, = project_profiles(cards, plans)
        self.assertEqual(profile["count"], 1)

    def test_revision_bound_basis_stable_identity_and_private_provenance(self):
        cards, plans = snapshot(self.anchor, self.live, self.alias)
        base, = project(*snapshot(self.anchor, self.live))
        full, = project(cards, plans)
        self.assertEqual(full["identity"], base["identity"])
        self.assertEqual(len(full["basis"]), 3)
        self.assertNotIn("减少重复填写", str(full))
        self.assertNotIn("source-a", str(full))
        self.assertFalse(full["confirmed"])
        self.assertNotIn("历史上线线索", {f["label"] for f in full["fields"]})
        self.alias["revision"] = self.alias["event"]["revision"] = 2
        after, = project_profiles(cards, plans)
        self.assertEqual(after["count"], 2)
        self.assertNotIn("c", [ref["id"] for ref in after["evidence"]])
        changed, = project(*snapshot(*(dict(c, branch="dev") for c in cards.values())))
        self.assertNotEqual(changed["identity"], full["identity"])
        self.anchor["astra"]["branch_verified"] = False
        self.assertFalse(project_profiles(cards, plans))

    def test_rejection_and_unverified_alias_never_supply_a_bridge(self):
        for override in (dict(labels_only=True), dict(branch_verified=False), dict(lifecycle="core"),
                         dict(quote="青枫平台的目标是减少重复填写。"), dict(evidence=0),
                         dict(quote="青枫平台不再使用英文名 Jade-Bridge-Core，目标是归档。")):
            anchor = deepcopy(self.anchor)
            anchor["astra"].update(override)
            self.assertNotIn("c", discover(*snapshot(anchor, self.live, self.alias)), override)
        for override in (dict(decision="reject"), dict(brain=dict(action="reject")),
                         dict(project=dict(name="青枫平台", state="rejected"))):
            cards, plans = snapshot(self.anchor, self.live, self.alias)
            plans["a"].update(override)
            self.assertNotIn("c", discover(cards, plans), override)

    def test_standalone_declaration_is_not_a_vote_and_component_is_not_an_alias(self):
        declaration = source("a", "青枫平台（英文名 Jade-Bridge-Core）。")
        self.assertEqual(discover(*snapshot(declaration, self.live, self.alias))["c"]["state"], "candidate")
        goal = source("x", "青枫平台的目标是减少重复填写。")
        links = discover(*snapshot(declaration, self.live, goal, self.alias))
        self.assertEqual(links["c"]["state"], "linked")
        self.assertEqual(set(links["c"]["supports"]), {"a", "b", "x"})
        component = source("a", "青枫平台的目标是兼容支付模块（Jade-Bridge-Core）。")
        self.assertNotIn("c", discover(*snapshot(component, self.live, goal, self.alias)))
        mixed = source("d", "青枫平台与红叶平台已完成交接。")
        self.assertFalse(discover(*snapshot(self.anchor, mixed)))

    def test_opposing_decisions_across_alias_remain_unconfirmed(self):
        a = source("a", "青枫平台（英文名 Jade-Bridge-Core）决定采用甲数据库。")
        b = source("b", "青枫平台已实现批量导入。")
        c = source("c", "Jade-Bridge-Core 决定采用乙数据库。")
        links = discover(*snapshot(a, b, c))
        self.assertEqual(links["c"]["state"], "candidate")

    def test_confirmed_live_alias_is_not_an_historical_alias(self):
        row = card(1, "工程说明", "英文名 Cedar River Desk，目标是复核。", explicit=True, topic="青枫平台")
        cards, plans = snapshot(row)
        plans["1"]["project"] = dict(name="青枫平台", state="linked")
        profile, = project_profiles(cards, plans)
        self.assertEqual(profile["aliases"], ["Cedar River Desk"])
        self.assertEqual(profile["confirmed"], 0)
