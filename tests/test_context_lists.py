"""Fresh synthetic lists for the ordinary automatic path. No external corpus."""
from time import perf_counter_ns
from statistics import median

import automatic
import context_preview
from test_retrieval_v2 import RetrievalFixture


def examples():
    for i, mark in enumerate(("- ", "* ", "• ", "1、")):
        for style in ("spoken", "all", "dated", "header", "properties", "plain", "hours", "variant", "archive"):
            topic = "岩岸观测"
            title = topic + "习惯"
            query = topic + "怎么安排"
            header = ""
            lines = []
            for j in range(9):
                extra = "整理附件，检查表格，" * (6 + i)
                line = {
                    "spoken": f"说到{topic}，第{j}组我还是喜欢沿岸走，{extra}到终点集合。",
                    "all": f"{topic}第{j}批先收齐所有表格，{extra}全部归入纸质档案。",
                    "dated": f"2026-03-{10+j} {topic}第{j}组采样，{extra}收到全套读数。",
                    "header": f"第{j}班先登记再整队，{extra}在北侧签到。",
                    "properties": f"{topic}第{j}区的照明条件：午后明亮，{extra}拍下所有样品。",
                    "hours": f"{topic}第{j}班到达时间为早上八点，{extra}资料全部入库，不要折叠。",
                    "variant": f"{topic}样本第{j}组每周三进场，{extra}暂未分配打包箱。",
                    "archive": f"2026-03-{10+j} {topic}第{j}组采样，{extra}所有签收单已入库。",
                    "plain": f"{topic}第{j}处到达后登记，{extra}原路返回。",
                }[style]
                lines.append(mark + line)
            if style == "header":
                title = "值班清单"
                header = "# 岩岸观测怎么安排\n我一般先核对名单。\n"
            if style in ("hours", "variant"):
                query = "岩岸观测什么时候到达" if style == "hours" else "岩岸观测样本什么时候进场"
            if style in ("dated", "archive"):
                query = "2026-03-16 岩岸观测"
            yield style, title, header + "\n".join(lines), query


class LongLists(RetrievalFixture):
    def test_parallel_lists_are_contiguous_and_complete(self):
        for style, title, body, query in examples():
            with self.subTest(style=style, size=len(body)):
                note = self.save(title, body)
                packet = self.store.context(self.codex, query, 4)
                self.assertEqual(len(packet["items"]), 1)
                item, = packet["items"]
                text = item["content"].strip("…")
                self.assertEqual(item["id"], note["id"])
                self.assertIn(text, body)
                self.assertIn("岩岸观测", text)
                self.assertLessEqual(len(item["content"]), 500)
                self.assertTrue(all(line in body.splitlines() for line in text.splitlines()))
                if style in ("dated", "archive"):
                    self.assertIn("2026-03-16", text)
                else:
                    self.assertGreaterEqual(len(text.splitlines()), 2)
                self.assertLessEqual(len(packet["text"]), 1600)
                self.assertLessEqual(automatic.estimated_tokens(packet["text"]), 1200)
                self.save(title, body, id=note["id"], revision=1, status="archived")

    def test_correction_and_same_subject_denial_outside_window(self):
        body = "- 桥面检测在白天执行。\n" + "- 港口清单按区域整理全部资料。\n" * 45
        for ending in ("更正：桥面检测已撤销。", "所有项目必须先获批。", "桥面检测不再执行。", "以上条件全部失效。"):
            self.save("沿江工作安排", body + "- " + ending)
        self.assertFalse(self.store.context(self.codex, "桥面检测")["items"])

    def test_dated_item_cannot_borrow_an_adjacent_answer(self):
        body = "- 2026-03-16 样册寄送日期。\n- 2026-03-17 仓库租金每月两千元。\n" + "- 请将全部表格统一归档。\n" * 53
        self.save("办公室安排", body)
        self.assertFalse(self.store.context(self.codex, "2026-03-16 仓库租金多少钱")["items"])

    def test_nested_clauses_and_live_preview(self):
        prefix = "- 材料全部入库。\n" * 47
        claim = "- 青叶机房周三开放。\n  - 只允许白班。\n- 但遇大雨时暂停。\n"
        body = prefix + claim + "- 后勤收齐所有清单。\n" * 46
        saved = self.save("日程", body)
        item, = self.store.context(self.codex, "青叶机房什么时候开放")["items"]
        self.assertIn(claim, item["content"])
        call = self.call()
        preview = context_preview.preview(self.store, self.owner, call["id"])
        self.assertEqual(preview["items"][0]["content"], item["content"])
        self.save("日程", body, id=saved["id"], revision=1, status="archived")
        self.assertFalse(context_preview.preview(self.store, self.owner, call["id"])["items"])


    def test_collective_object_in_unrelated_section_has_no_global_force(self):
        body = "## 库房\n核收所有表格。" + "清点物品。" * 145 + "\n## 新桥选色\n涂层选雾蓝。仅限室内。"
        self.save("选材清单", body)
        item, = self.store.context(self.codex, "新桥选色")["items"]
        self.assertIn("涂层选雾蓝。仅限室内。", item["content"])

    def test_nested_headings_then_similar_tasks(self):
        header = "# 船坞观察笔记\n## 日常细则\n"
        lines = [f"- 船坞观察第{i}班检查靠岸条件，收好所有表单，" + "清点人数，" * 9 + "签字归档。" for i in range(15)]
        self.save("日程", header + "\n".join(lines))
        result, = self.store.context(self.codex, "船坞观察")["items"]
        self.assertIn(lines[0], result["content"])
        self.assertIn(lines[1], result["content"])

    def test_multiple_topic_sections_cannot_lend_dates_to_each_other(self):
        flood = "# 防洪排水\n## 东堤抽水\n" + "- 2026-03-03 东堤抽水用柴油机。\n" * 24
        bridge = "## 西桥清运\n" + "- 2026-03-04 西桥清运用吊车。\n" * 24
        self.save("合用手册", flood + bridge)
        self.assertFalse(self.store.context(self.hermes, "2026-03-03 西桥清运")["items"])

    def test_late_numbered_log_and_intro_which_is_not_a_prerequisite(self):
        intro = "场地照明条件：晴天，按原顺序记录。\n"
        body = intro + "\n".join(
            f"2025-08-{i:02d} 海坡观测，所有传感器读数正常。" + "按序登记附件。" * 8 for i in range(1, 16))
        self.save("海坡观测", body)
        result, = self.store.context(self.codex, "2025-08-14 海坡观测")["items"]
        self.assertIn("2025-08-14", result["content"])
        self.assertNotIn("2025-08-13", result["content"])



def compare():
    case = RetrievalFixture()
    case.setUp()
    try:
        hits, whole, times = [], [], []
        for i, (_, title, body, query) in enumerate(examples()):
            row = case.save(title, body)
            for run in range(4):
                start = perf_counter_ns()
                items = case.store.context(case.codex, query, 4)["items"]
                if run:
                    times.append((perf_counter_ns()-start)/1e6)
            if items and items[0]["id"] == row["id"]:
                hits.append(i)
                if all(line in body.splitlines() for line in items[0]["content"].strip("…").splitlines()):
                    whole.append(i)
            case.save(title, body, id=row["id"], revision=1, status="archived")
        print("hit", hits, "intact", len(whole), "n", len(times), "p50", round(median(times), 2),
              "p95", round(sorted(times)[-4], 2))
    finally:
        case.doCleanups()


if __name__ == "__main__":
    compare()
