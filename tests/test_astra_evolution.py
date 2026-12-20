"""Private, synthetic snapshots only. No files, model calls or database."""
from copy import deepcopy
from unittest import TestCase

from astra_evolution import build


def card(uid, quote, *, subject="图册导出", branch="", owner="one", **astra):
    event = dict(id="e-" + uid, note=uid, revision=1, owner=owner, project="lab", scope="private",
                 status="active", source="historical", occurred=10000, received=12000, batch="import")
    analysis = dict(subject=subject, quote=quote, domain="软件开发", role="规则",
                    period="持续有效", applies="操作参考", evidence=2, origin_id="source-" + uid)
    analysis.update(astra)
    return dict(id=uid, revision=1, branch=branch, title="原始记录", body="不展示的其他段落",
                event=event, astra=analysis, record=None, topic="", explicit=False,
                metadata=False, project_keys=[], kind="fact", bucket="fact")


def snapshot(*cards, reviews=(), plans=None):
    return build({c["id"]: c for c in cards}, plans or {}, reviews=reviews)


def daily(route="neighbor", state="pending"):
    return dict(job="daily-job", provider="astra", trigger="daily", route=route, state=state,
                refs=[dict(note="a", revision=1), dict(note="b", revision=1)])


def linked(*cards):
    return {c["id"]: dict(project=dict(name="青松", state="linked")) for c in cards}


EMPTY = dict(edges=[], timelines=[], facts=[])


class Evolution(TestCase):
    def test_change_keeps_both_revisions_and_never_confirms(self):
        a = card("a", "2026-10-20 图册导出格式改为PDF。", role="纠正")
        b = card("b", "2026年10月8日，图册导出格式为SVG。", period="历史状态")
        original = deepcopy((a, b))
        result = snapshot(a, b)
        self.assertEqual(snapshot(b, a), result)
        self.assertEqual((a, b), original)
        edge, = result["edges"]
        self.assertEqual((edge["kind"], edge["status"], edge["directed"]), ("change", "pending", True))
        self.assertEqual(edge["source"], dict(id="b", revision=1, evidence=2, date="2026-10-08", date_basis="quote"))
        timeline, = result["timelines"]
        self.assertEqual(timeline["kind"], "subject")
        for ref, point in zip((edge["source"], edge["target"]), timeline["refs"], strict=True):
            self.assertEqual({k: point[k] for k in ref}, ref)
        self.assertEqual(timeline["refs"][1]["stage"], "修订记录")
        for secret in ("SVG", "PDF", "其他段落", "source-a", "import", "10000"):
            self.assertNotIn(secret, str(result))

    def test_no_time_from_import_or_file_order(self):
        a = card("a", "图册导出格式为SVG。")
        b = card("b", "图册导出格式为PDF。")
        b["event"].update(occurred=10001, seq=2)
        out = snapshot(a, b)
        self.assertFalse(out["timelines"])
        edge, = out["edges"]
        self.assertEqual((edge["kind"], edge["status"], edge["directed"]), ("conflict", "conflict", False))
        self.assertFalse(edge["source"]["date"])
        with_review = snapshot(a, b, reviews=[daily(state="accepted")])
        self.assertEqual({e["status"] for e in with_review["edges"]}, {"conflict", "confirmed"})
        a["astra"]["source_date"] = "2025-02-28"
        b["astra"]["source_date"] = "2026-01-01"
        out = snapshot(a, b)
        self.assertEqual(out["edges"][0]["kind"], "conflict")
        self.assertEqual({r["date_basis"] for r in out["timelines"][0]["refs"]}, {"source"})
        b["astra"]["source_date"] = "2026-02-30"
        self.assertFalse(snapshot(a, b)["timelines"])

    def test_exact_transition_without_timestamp_and_unrelated_claims(self):
        a = card("a", "图册导出格式从SVG改为PDF。")
        b = card("b", "图册导出格式为SVG。")
        edge, = snapshot(a, b)["edges"]
        self.assertEqual((edge["kind"], edge["source"]["id"], edge["target"]["id"]), ("change", "b", "a"))
        c = card("c", "图册导出需先预览文件。")
        self.assertEqual(snapshot(b, c), EMPTY)
        self.assertEqual(snapshot(a, c), EMPTY)

    def test_duplicates_and_supplements_are_distinct(self):
        a = card("a", "2026-02-01 图册导出保留封面。")
        b = card("b", "2026-04-01 补充：图册导出另需保留页码。")
        copy = card("copy", a["astra"]["quote"])
        out = snapshot(a, b, copy)
        self.assertEqual([e["kind"] for e in out["edges"]], ["duplicate", "supplement"])
        self.assertEqual([r["id"] for r in out["timelines"][0]["refs"]], ["a", "b"])
        b["astra"]["origin_id"] = a["astra"]["origin_id"]
        self.assertEqual(snapshot(a, b), EMPTY)

    def test_interleaved_attributes_and_undated_explicit_supplement(self):
        a = card("a", "2026-04-03 图册导出格式为SVG。")
        b = card("b", "2026-04-04 图册导出字号为16。")
        c = card("c", "2026-04-05 图册导出格式改为PDF。")
        change, = snapshot(a, b, c)["edges"]
        self.assertEqual((change["source"]["id"], change["target"]["id"]), ("a", "c"))
        self.assertFalse(snapshot(a, dict(c, astra=dict(c["astra"], role="偏好")))["edges"])
        base = card("b", "图册导出保留封面。")
        extra = card("a", "图册导出保留封面，另需保留页码。")
        result = snapshot(base, extra)
        supplement, = result["edges"]
        self.assertEqual((supplement["kind"], supplement["source"]["id"]), ("supplement", "b"))
        self.assertFalse(result["timelines"])
        denied = card("d", "2026-05-01 图册导出不得补充页码。")
        self.assertFalse(snapshot(a, denied)["edges"])

    def test_uncertainty_copies_and_masks_cannot_supply_changes(self):
        a = card("a", "图册导出格式为SVG。")
        for quote in ("如果需要，图册导出格式改为PDF。", "图册导出格式不改为PDF。", "建议图册导出格式改为PDF。",
                      "图册导出仅限内测。", "图册导出格式为SVG，外部使用PDF。"):
            with self.subTest(quote=quote):
                self.assertEqual(snapshot(a, card("b", quote)), EMPTY)
        for opts in (dict(role="待核实"), dict(evidence=0), dict(period="需复核"), dict(masked=True),
                     dict(applies="适用范围待核实"), dict(period="已废弃"), dict(isolated=True),
                     dict(lifecycle="expired"), dict(subject="虚构"), dict(origin_id="source-a")):
            self.assertEqual(snapshot(a, card("b", a["astra"]["quote"], **opts)), EMPTY)

    def test_review_states_and_timeline_route(self):
        a = card("a", "2026-04-01 图册导出完成回归测试。")
        b = card("b", "2026-03-01 图册导出完成开发。")
        for route, state, kind, status in (("neighbor", "pending", "related", "pending"),
                                           ("timeline", "accepted", "progress", "confirmed"),
                                           ("conflict", "accepted", "conflict", "conflict"),
                                           ("duplicate", "pending", "duplicate", "pending")):
            edge, = snapshot(a, b, reviews=[daily(route, state)])["edges"]
            self.assertEqual((edge["kind"], edge["status"], edge["job"], edge["state"]),
                             (kind, status, "daily-job", state))
            self.assertEqual(edge["directed"], route == "timeline")
            if edge["directed"]:
                self.assertEqual(edge["source"]["id"], "b")
        for state in ("rejected", "undone"):
            self.assertEqual(snapshot(a, b, reviews=[daily(state=state)]), EMPTY)
            self.assertEqual(snapshot(a, b, reviews=[daily(), daily(state=state)]), EMPTY)

    def test_daily_requires_matching_revisions_and_both_sides(self):
        a = card("a", "图册导出完成开发。")
        b = card("b", "打印完成测试。", subject="打印")
        b.pop("astra")
        b["event"]["source"] = "learning"
        review = daily()
        review["suggestions"] = [dict(kind="related", evidence=review.pop("refs"))]
        edge, = snapshot(a, b, reviews=[review])["edges"]
        self.assertEqual((edge["status"], edge["subject"], edge["target"]["evidence"]), ("pending", "", 0))
        self.assertEqual(snapshot(a, reviews=[review]), EMPTY)
        for change in (dict(provider="flash"), dict(state="done"), dict(trigger="curator"),
                       dict(task="audit"), dict(route="unsupported"), dict(findings=[])):
            self.assertEqual(snapshot(a, b, reviews=[dict(review, **change)]), EMPTY)
        stale = daily()
        stale["refs"][0]["event"] = "superseded"
        self.assertEqual(snapshot(a, b, reviews=[stale]), EMPTY)
        b["revision"] = b["event"]["revision"] = 2
        self.assertEqual(snapshot(a, b, reviews=[review]), EMPTY)

    def test_project_branch_owner_and_exclusion_boundaries(self):
        text = "图册导出格式为SVG。"
        a, b = card("a", text), card("b", text)
        for changes in (dict(owner="other"), dict(branch="test"), dict(isolated=True)):
            self.assertEqual(snapshot(a, card("b", text, **changes), reviews=[daily()]), EMPTY)
        for changed in (dict(b, metadata=True), dict(b, locked=True), dict(b, excluded=True),
                        dict(b, title="分支 dev"), dict(b, record=dict(branch="release")),
                        dict(b, event=dict(b["event"], revision=2)), dict(b, event=dict(b["event"], status="retired"))):
            self.assertEqual(snapshot(a, changed, reviews=[daily()]), EMPTY)
        plans = {uid: dict(project=dict(state="linked", name=name)) for uid, name in zip("ab", ("青松", "白桦"))}
        self.assertEqual(snapshot(a, b, plans=plans, reviews=[daily()]), EMPTY)
        plans["b"]["project"]["name"] = "青松"
        self.assertEqual(snapshot(a, b, plans=plans)["edges"][0]["project"], "青松")

    def test_project_spans_distinct_subjects_without_certifying_milestones(self):
        cards = [card("a", "已决定采用双栏目录。", subject="双栏目录", role="决策", source_date="2026-01-10"),
                 card("b", "分页导航已实现。", subject="分页导航", role="进展", source_date="2026-01-15"),
                 card("c", "2026年1月18日 搜索回归测试通过，尚未上线。", subject="搜索回归", role="进展",
                      source_date="2026-02-17"),
                 card("d", "计划下周发布新版。", subject="发布新版", role="进展", source_date="2026-01-20"),
                 card("e", "查询优化已正式上线。", subject="查询优化", role="事实", source_date="2026-01-27"),
                 card("f", "检索体验验收通过。", subject="检索体验", role="进展", source_date="2026-01-31")]
        out = snapshot(*reversed(cards), plans=linked(*cards))
        self.assertFalse(out["edges"])
        line, = out["timelines"]
        self.assertEqual((line["kind"], line["project"], line["branch"], line["subject"]),
                         ("project", "青松", "", ""))
        refs = line["refs"]
        self.assertEqual([r["id"] for r in refs], list("abcdef"))
        self.assertEqual([r["stage"] for r in refs],
                         ["决策记录", "实现记录", "测试通过记录", "", "上线记录", "验收记录"])
        self.assertEqual((refs[0]["date_label"], refs[0]["role"], refs[0]["period"]), ("资料日期", "决策", "持续有效"))
        self.assertEqual((refs[2]["date_label"], refs[2]["date"], refs[2]["subject"]),
                         ("原文日期", "2026-01-18", "搜索回归"))
        for secret in ("计划下周", "其他段落", "source-a", "已正式上线"):
            self.assertNotIn(secret, str(out))

    def test_project_requires_three_independent_linked_revisions(self):
        a, b, c = cards = [card(uid, subject + "已实现。", subject=subject, project_hint="青松",
                               source_date=f"2026-03-0{i}")
                           for i, (uid, subject) in enumerate(zip("abc", ("双栏目录", "导出组件", "预览窗口")), 1)]
        plans = linked(*cards)
        self.assertEqual(snapshot(*cards), EMPTY)
        self.assertEqual(snapshot(a, b, plans=plans), EMPTY)
        for patch in (dict(project=dict(name="青松", state="candidate")), dict(steps=["hold"]),
                      dict(model="declined"), dict(project=dict(name="白桦", state="linked"))):
            self.assertEqual(snapshot(*cards, plans=dict(plans, c=patch)), EMPTY)
        for patch in (dict(origin_id="source-b"), dict(origin_id=""), dict(masked=True),
                      dict(lifecycle="expired"), dict(isolated=True), dict(role="待核实"), dict(source_date="")):
            self.assertEqual(snapshot(a, b, dict(c, astra=dict(c["astra"], **patch)), plans=plans), EMPTY)
        self.assertEqual(snapshot(a, b, dict(c, branch="dev"), plans=plans), EMPTY)
        for state in ("rejected", "undone"):
            self.assertEqual(snapshot(*cards, plans=plans, reviews=[daily(state=state)]), EMPTY)
        self.assertEqual(snapshot(*[dict(r, astra=dict(r["astra"], source_date="2026-03-01"))
                                    for r in cards], plans=plans), EMPTY)

    def test_conditional_language_is_no_milestone_or_second_copy_of_the_timeline(self):
        cards = [card("a", "图册导出若完成回归，已上线的版本再另存。", source_date="2026-01-01"),
                 card("b", "图册导出在测试环境已上线。", source_date="2026-01-02"),
                 card("c", "图册导出验收未通过。", source_date="2026-01-03")]
        line, = snapshot(*cards, plans=linked(*cards))["timelines"]
        self.assertEqual(line["kind"], "project")
        self.assertFalse(any(r["stage"] for r in line["refs"]))

    def test_project_changes_need_matching_evidence_even_if_the_labels_changed(self):
        a = card("a", "图册导出格式为SVG。", role="决策", source_date="2026-01-01")
        b = card("b", "目录底色调整为蓝色。", subject="目录底色", role="决策", source_date="2026-02-01")
        c = card("c", "图册导出格式从SVG改为PDF。", subject="导出格式", role="纠正", source_date="2026-03-01")
        copy = card("d", a["astra"]["quote"], subject="导出格式", role="决策", source_date="2026-04-01")
        plans = linked(a, b, c, copy)
        result = snapshot(a, b, c, copy, plans=plans)
        change, duplicate = result["edges"]
        self.assertEqual((change["kind"], change["source"]["id"], change["target"]["id"]), ("change", "a", "c"))
        self.assertEqual((change["status"], duplicate["kind"]), ("pending", "duplicate"))
        line, = [t for t in result["timelines"] if t["kind"] == "project"]
        self.assertEqual([r["id"] for r in line["refs"]], list("abc"))
        c["astra"]["applies"] = "个人偏好"
        self.assertFalse(snapshot(a, b, c, plans=plans)["edges"])
