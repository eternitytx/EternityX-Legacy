"""Synthetic regressions for the shared Ask and automatic retrieval constraints."""

from datetime import datetime, timezone
import tempfile
import unittest
from unittest.mock import patch

import agent_ask
import ask_routes as routes
from memory import Store
from test_store import Stub


class SameVector(Stub):
    # Identical scores make any unsupported attribute or stale date competitive.
    def encode(self, text):
        return super().encode("same")


class Tuesday(datetime):
    @classmethod
    def now(cls, tz):
        # Tuesday 00:30 in Shanghai, still Monday in UTC.
        return cls(2026, 12, 14, 16, 30, tzinfo=timezone.utc).astimezone(tz)


class RetrievalConstraints(unittest.TestCase):
    def setUp(self):
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()), SameVector())
        self.author = self.store.auth(self.store.issue("User", "Fixture", "Studio", "studio", True))
        self.reader = self.store.auth(self.store.issue("User", "Fixture", "Reader", "read", True))
        self.other = self.store.auth(self.store.issue("Other", "Fixture", "Studio", "studio", True))
        self.enterContext(patch.object(routes, "datetime", Tuesday))

    def note(self, title, body, when=None, *, author=None, **options):
        row = self.store.save(author or self.author, dict(title=title, body=body, **options))
        if when:
            with self.store.db(True) as db:
                db.execute("UPDATE notes SET updated=? WHERE id=?", (when, row["id"]))
        return row

    def results(self, query):
        context = self.store.context(self.reader, query)
        yield "context", context["items"]
        for depth in ("auto", "fast", "smart", "deep", "explore"):
            answer = agent_ask.collect(self.store, self.reader, agent_ask.Request(query=query, depth=depth))
            yield depth, answer["sources"]

    def assert_ids(self, query, expected, *, check_search=False):
        ids = {row["id"] for row in expected}
        for mode, rows in self.results(query):
            with self.subTest(mode=mode, query=query):
                self.assertEqual({r["id"] for r in rows}, ids)
        if check_search:
            self.assertEqual({r["id"] for r in self.store.search(self.reader, query)}, ids)

    def test_shanghai_day_boundaries_before_lexical_and_vector_limits(self):
        def write(detail, stamp, **options):
            return self.note("画室轮值", "画室轮值由" + detail + "负责。", stamp, **options)

        write("夏荷", "2026-12-13T15:59:59.999+00:00")
        early = write("禾木", "2026-12-13T16:00:00.000+00:00")
        late = write("银杏", "2026-12-14T15:59:59.999+00:00")
        write("未核对", "2026-12-14T11:00:00.000+00:00", status="draft")
        write("其他成员", "2026-12-14T11:00:00.000+00:00", author=self.other)
        for k in range(52):
            write("画室轮值补充" + str(k), "2026-12-14T16:00:00.000+00:00")
        seen = set()
        original = self.store.vectors.batches

        def capture(*args):
            for spans, matrix in original(*args):
                seen.update(uid for uid, _ in spans)
                yield spans, matrix

        with patch.object(self.store.vectors, "batches", side_effect=capture):
            self.assert_ids("昨天画室轮值", [early, late], check_search=True)
            self.assert_ids("画室轮值 yesterday", [early, late], check_search=True)
        self.assertEqual(seen, {early["id"], late["id"]})
        self.assert_ids("昨天和今天画室轮值", [], check_search=True)

    def test_hidden_hits_keep_the_date_bindings(self):
        current = self.note("会议室清单", "会议室清单记录屏幕。", "2026-12-14T08:00:00+08:00")
        hidden = self.note("会议室清单", "会议室清单记录投影仪。", "2026-12-14T09:00:00+08:00")
        self.note("会议室清单", "会议室清单记录白板。", "2026-12-15T00:00:00+08:00")
        with patch("evolution.hints", return_value={hidden["id"]: 0.0}):
            self.assert_ids("昨天会议室清单", [current], check_search=True)

    def test_calendar_and_material_names_can_be_non_attributes(self):
        self.assertIsNone(routes.requested_window("今日头条广告"))
        self.assertIsNone(routes.constraints("办理手续需要提交什么材料？"))
        self.assertIsNone(routes.constraints("设备材料"))

    def test_weekday_uses_local_calendar_and_current_visible_revision(self):
        old = self.note("素描课程", "素描课程在人像教室。", "2026-12-07T00:00:00+08:00")
        end = self.note("素描课程", "素描课程在石膏教室。", "2026-12-13T23:59:59+08:00")
        now = self.note("素描课程", "素描课程在静物教室。", "2026-12-14T00:00:00+08:00")
        self.assert_ids("素描课程上周", [old, end], check_search=True)
        self.assert_ids("上个星期天素描课程", [end], check_search=True)
        self.assert_ids("素描课程 last week", [old, end])
        self.assert_ids("素描课程本周一", [now])
        self.note("素描课程", "素描课程新的地址。", "2026-12-15T00:00:00+08:00",
                  id=old["id"], revision=old["revision"])
        self.assert_ids("上周一素描课程", [], check_search=True)
        self.assert_ids("今天素描课程", [old], check_search=True)

    def test_exact_value_and_unit_are_needed_not_just_the_heading(self):
        for q, bad, answer in (
            ("海棠校车几点出发？", "海棠校车周三出发。", "海棠校车上午八点出发。"),
            ("海棠校车编号是多少？", "海棠校车编号尚未填写。", "海棠校车编号为 FS-418。"),
            ("海棠校车名额是多少？", "海棠校车优先开放预约。", "海棠校车限乘十二人。"),
            ("海棠校车车厢温度是多少？", "海棠校车配有 2 部空调。", "海棠校车车厢温度为 23℃。"),
        ):
            with self.subTest(query=q):
                self.note("海棠校车", bad)
                self.assert_ids(q, [])
                good = self.note("海棠校车", answer)
                self.assert_ids(q, [good])
                self.note("海棠校车", answer, id=good["id"], revision=1, status="archived")

    def test_material_cannot_be_inferred_from_color_or_cost(self):
        self.note("折叠车棚", "车棚顶为浅蓝色，报价六百元。")
        self.note("折叠车棚", "车棚顶设计已发布，材质尚未确认。")
        good = self.note("折叠车棚", "车棚顶使用防水尼龙。")
        self.assert_ids("折叠车棚顶是什么材料？", [good])
        self.assert_ids("折叠车棚 车棚顶材料", [good])

    def test_attribute_in_long_tail_and_negative_predicate(self):
        good = self.note("木雕工具", "木雕工具清点完成。" + "整理清单。" * 240 + "木雕工具禁止使用钢刷。")
        self.note("木雕工具", "木雕工具使用毛刷。禁止挤压木料。")
        self.assert_ids("木雕工具不能用什么？", [good])
        for _, rows in self.results("木雕工具不能用什么？"):
            self.assertIn("禁止使用钢刷", rows[0].get("content") or rows[0]["excerpt"])

    def test_equivalent_practices_share_one_slot_without_merging_conflicts(self):
        one = self.note("青荫周报格式规范", "青荫周报统一使用三栏布局。")
        two = self.note("青荫周报排版要求", "青荫周报制作时一律用三栏布局。")
        different = self.note("青荫周报格式规范", "青荫周报统一使用四栏布局。")
        narrower = self.note("青荫周报排版要求", "青荫周报打印时一律用三栏布局。")
        for mode, rows in self.results("青荫周报使用什么布局？"):
            ids = {r["id"] for r in rows}
            self.assertEqual(len(ids & {one["id"], two["id"]}), 1, mode)
            self.assertTrue({different["id"], narrower["id"]} <= ids, mode)
        trace = self.store.state(self.author)["calls"][0]["trace"]
        self.assertEqual(trace["repeated"], 1)
        self.assertEqual(trace["returned"], 3)
        self.assertEqual(trace["ranked"], trace["filtered"] + trace["returned"])

    def test_generic_headings_cannot_collapse_distinct_subjects_or_identifiers(self):
        key = routes.citation_key
        self.assertNotEqual(key("A 部门", "月报统一采用简版。"), key("B 部门", "月报一律采用简版。"))
        self.assertNotEqual(key("巡检报告", "巡检报告默认使用 V2。"), key("巡检报告", "巡检报告默认用 V3。"))
        self.assertNotEqual(key("巡检报告", "巡检报告默认使用简版。"), key("巡检报告", "巡检报告禁止使用简版。"))
        self.assertEqual(key("巡检报告偏好", "巡检报告默认使用简版。"), key("巡检报告", "巡检报告默认采用简版。"))
