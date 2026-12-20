"""Synthetic peers with overlapping topics, local rules and section boundaries."""
import automatic
from test_retrieval_v2 import RetrievalFixture

FIELDS = ("货架标识", "打包工具", "配送路线", "验收入库", "灯具维修", "人员培训", "钥匙交接", "货车调度",
          "表格印刷", "照明电源", "纸箱回收", "园区绿化")


def variants():
    for heading in ("", "## {}", "**{}**"):
        for sep in ("：", " "):
            lines = []
            for i, key in enumerate(FIELDS):
                if heading and i % 4 == 0:
                    lines.append(heading.format(("东岸", "北岸", "南岸")[i//4] + "细则"))
                lines.append(f"- 青沙库房{key}{sep}默认不得外包，" + "按班次分配，登记工时。" * 6 + "全部留档。")
            for query in ("青沙库房日常安排", "青沙库房", "青沙库房灯具维修默认不得外包"):
                yield "\n".join(lines), query


class ListScopes(RetrievalFixture):
    def test_parallel_rules(self):
        for body, query in variants():
            with self.subTest(query=query, first=body[:16]):
                row = self.save("青沙库房日常安排", body)
                try:
                    item, = self.store.context(self.codex, query)["items"]
                    quote = item["content"].strip("…")
                    self.assertIn(quote, body)
                    self.assertGreaterEqual(quote.count("- "), 2)
                    self.assertLessEqual(len(item["content"]), 500)
                    self.assertLessEqual(quote.count("细则"), 1)
                    if "维修" in query:
                        self.assertIn("灯具维修", quote)
                finally:
                    self.save("青沙库房日常安排", body, id=row["id"], revision=1, status="archived")

    def test_heading_owns_following_rows(self):
        body = "\n".join("## " + name + "\n" + ("- 纸张默认不得折叠，装箱归档。\n" * 18)
                         for name in ("东岸资料", "北岸图册", "南岸资料"))
        self.save("文件流转", body)
        packet = self.store.context(self.codex, "北岸图册")
        item, = packet["items"]
        self.assertIn("## 北岸图册\n- 纸张", item["content"])
        self.assertNotIn("南岸", item["content"])
        self.assertNotIn("东岸", item["content"])
        self.assertLessEqual(len(packet["text"]), 1600)
        self.assertLessEqual(automatic.estimated_tokens(packet["text"]), 1200)

    def test_optional_neighbor_cannot_lose_its_denial(self):
        body = ("- 青沙库房灯具维修：白天检查。\n- 青沙库房钥匙交接：允许外包。\n"
                + "- 青沙库房档案整理：按年入库。\n" * 40 + "- 青沙库房钥匙交接：不得外包。")
        self.save("青沙库房", body)
        for query in ("青沙库房", "青沙库房灯具维修"):
            item, = self.store.context(self.codex, query)["items"]
            self.assertIn("灯具维修", item["content"])
            self.assertNotIn("允许外包", item["content"])

    def test_same_key_and_document_rules_cannot_be_separated(self):
        prefix = ("## 值班\n- 青沙库房灯具维修：允许外包。\n"
                  + "- 青沙库房物资清点：按季登记。\n" * 42 + "## 附录\n")
        for tail in ("青沙库房灯具维修：夜间不得外包。", "雨天，维修不得外包。",
                     "所有项目必须先复核。", "更正：原安排作废。"):
            self.save("青沙库房日常安排", prefix + "- " + tail)
        self.assertFalse(self.store.context(self.codex, "青沙库房灯具维修")["items"])
