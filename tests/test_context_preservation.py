"""Whole-source invariants and a repeatable synthetic Store.context comparison."""

import math
import statistics
import time
from unittest.mock import patch

import ask_routes
import automatic
from test_retrieval_v2 import RetrievalFixture


def samples():
    yield ("插画装订规范", "插画装订规范", "\n".join(
        f"- 插画装订的{part}按样张核对，" + "逐页检查页面边缘，" * 4 + "完成签字。"
        for part in ("内页", "封面", "书脊", "封底", "扉页")), "fact")
    yield ("岸灯工序", "岸灯工序", "\n".join(
        f"{part}：" + "按照片逐一复查接点，" * 7 + "签收归档。"
        for part in ("启用", "清点", "移交")), "fact")
    yield ("展板偏好 2025-06-17", "展板偏好 2025-06-17",
           "展板偏好仅用于室内。\n" + "\n".join(
               f"- 展板{part}优先采用{color}，" + "保持低对比度，" * 9 + "不使用浮雕。"
               for part, color in (("标题", "墨绿"), ("图例", "暖白"), ("底纹", "灰蓝"))), "preference")
    yield ("键盘布局 V3", "键盘布局 V3", "键盘布局 V3 为当前方案。\n" + "\n".join(
        f"  {mark} 键盘布局{part}沿用旧习惯。" + "对照键位表，" * 10 + "保留映射。"
        for mark, part in (("-", "左区"), ("*", "右区"), ("•", "小键盘"))), "preference")
    yield ("清点单 R-84", "清点单 R-84",
           "品类：沿岸装备。\n签核批次：R-84。\n存放要求：" + "按分区依次登记，" * 27 + "最终确认。", "fact")
    yield ("配色指南", "配色指南",
           "配色指南推荐雾蓝。\n" + "室内用色请对照样卡。" * 20 + "\n仅适用纸质版。", "preference")
    yield ("2025-06-18 墨稿排版的偏好是什么", "墨稿排版偏好 2025-06-18",
           "墨稿排版用细字。\n" + "\n".join(
               f"- 墨稿排版偏好{part}居左，" + "行距保持一致，" * 10 + "不加底纹。"
               for part in ("短栏", "长栏", "附录")), "preference")
    yield ("我平常的旋钮映射 V4 怎么设置", "旋钮映射 V4",
           "旋钮映射 V4 仅限左手模式。\n" + "\n".join(
               f"{part}  旋钮映射保留原键位，" + "依照示意图，" * 9 + "微调阻尼。"
               for part in ("1)", "2、", "·")), "preference")
    yield ("票据检核规则", "票据检核说明", "票据检核规则要求双人确认。\n" +
           "\n".join(f"- {value}按原单校验。" + "核对印章。" * 11 for value in ("总额", "总数", "经手人")), "fact")
    yield ("北湾帆具", "北湾帆具",
           "北湾帆具按双线缝合。\n" + "逐块复查材质。" * 146 + "\n报送仓管。", "fact")


class Preservation(RetrievalFixture):
    def test_single_source_does_not_lose_fields(self):
        for query, title, body, kind in samples():
            with self.subTest(query=query):
                note = self.save(title, body, kind=kind)
                packet = self.store.context(self.codex, query, 1)
                self.assertEqual([item["id"] for item in packet["items"]], [note["id"]])
                quote = packet["items"][0]["content"]
                if len(body) <= 500:
                    self.assertEqual(quote, body)
                else:
                    self.assertIn(quote.strip("…"), body)
                    self.assertIn("双线缝合", quote)
        self.assertFalse(self.store.context(self.codex, "红色凉亭")["items"])

    def test_no_tokenizer_per_field_for_uncontested_note(self):
        body = "\n".join(f"- 装订规范第{i}项须由库管确认。" for i in range(23))
        self.save("装订规范", body)
        with patch.object(ask_routes, "signals", wraps=ask_routes.signals) as calls:
            hit, = self.store.context(self.codex, "装订规范", 1)["items"]
        self.assertEqual(hit["content"], body)
        self.assertLessEqual(calls.call_count, 4)

    def test_version_header_and_long_contiguous_scope(self):
        intro = "生效日期：2025-05-18\n- 画架安装只限室内。\n- 画架安装保留原有固定点。\n"
        body = intro + "- 依序检查每个支架上的标记。\n" * 60
        row = self.save("画架安装偏好", body, kind="preference")
        query = "2025-05-18 画架安装偏好是什么"
        hit, = self.store.context(self.hermes, query, 1)["items"]
        self.assertTrue(hit["content"].startswith(intro))
        self.assertTrue(hit["content"].endswith("。\n…"))
        self.assertLessEqual(len(hit["content"]), 500)
        self.save(row["title"], body + "- 更正，以上固定点已作废。", id=row["id"], revision=1)
        self.assertFalse(self.store.context(self.hermes, query, 1)["items"])


def compare():
    """Use the same fixtures against an isolated checkout on PYTHONPATH."""
    fixture = RetrievalFixture()
    fixture.setUp()
    try:
        queries = []
        for query, title, body, kind in samples():
            note = fixture.save(title, body, kind=kind)
            queries.append((query, note["id"], body))
        with fixture.store.db(True) as db:
            for i in range(96):
                fixture.store.save(fixture.owner, dict(title=f"红色索引{i}", body="红色库房盘点。" * 47), transaction=db)
        times = []
        for run in range(13):
            kept, whole, restricted = [], [], 0
            for i, (query, expected, body) in enumerate(queries):
                start = time.perf_counter_ns()
                packet = fixture.store.context(fixture.codex, query, 1)
                if run:
                    times.append((time.perf_counter_ns() - start) / 1e6)
                restricted += fixture.call()["trace"]["restricted"]
                if packet["items"] and packet["items"][0]["id"] == expected:
                    kept.append(i)
                    if packet["items"][0]["content"] == body:
                        whole.append(i)
                assert len(packet["text"]) <= 1600 and automatic.estimated_tokens(packet["text"]) <= 1200
        print("top1", kept, "intact", whole, "restricted", restricted, "n", len(times),
              "median_ms", round(statistics.median(times), 2),
              "p95_ms", round(sorted(times)[math.ceil(.95*len(times))-1], 2))
        with fixture.store.db(True) as db:
            for i in range(72):
                body = "\n".join(f"- 水位登记{part}均须保留，" + "核对手写记录，" * 6 + "不得大意。"
                                  for part in ("甲区", "乙区", "丙区", "丁区", "戊区", "己区"))
                fixture.store.save(fixture.owner, dict(title=f"水位登记分组{i}", body=body), transaction=db)
        times = []
        for run in range(22):
            start = time.perf_counter_ns()
            packet = fixture.store.context(fixture.codex, "水位登记", 4)
            if run >= 2:
                times.append((time.perf_counter_ns() - start) / 1e6)
        trace = fixture.call()["trace"]
        print("crowded", len(packet["items"]), "ranked", trace["ranked"], "restricted", trace["restricted"],
              "median_ms", round(statistics.median(times), 2), "p95_ms", round(sorted(times)[-2], 2))
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    compare()
