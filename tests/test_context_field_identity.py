"""Independent synthetic entity attributes sharing a vocabulary."""
from test_retrieval_v2 import RetrievalFixture
import automatic

KEYS = ("设备档案", "用户配色", "系统时钟", "发布节奏", "设备序列", "用户标牌",
        "系统图标", "发布签名", "设备接线", "用户分组", "系统字体", "发布批次")


def samples():
    for kind in ("entity", "fact"):
        for style in ("：", " ", "：默认"):
            for heading in ("", "## 星湾设备说明\n"):
                for change in ("不可外借", "改为人工登记"):
                    lines = []
                    for i, key in enumerate(KEYS):
                        rule = change if i else "使用蓝色封套"
                        lines.append(f"- {key}{style}{rule}，由用户在系统发布前核对设备。" +
                                     "请核对表格上的编号和归档信息。" * 4 + "抄送值班组。")
                    yield kind, heading + "\n".join(lines)


class FieldIdentity(RetrievalFixture):
    def test_repeated_vocabulary_does_not_join_unrelated_attributes(self):
        for kind, body in samples():
            with self.subTest(kind=kind, start=body[:40], end=body[-105:-70]):
                row = self.save("星湾设备说明", body, kind=kind)
                try:
                    packet = self.store.context(self.codex, "设备档案")
                    item, = packet["items"]
                    self.assertIn("蓝色封套", item["content"])
                    self.assertIn(item["content"].strip("…"), body)
                    self.assertLessEqual(len(item["content"]), 500)
                    self.assertLessEqual(automatic.estimated_tokens(packet["text"]), 1200)
                finally:
                    self.save("星湾设备说明", body, id=row["id"], revision=1, status="archived", kind=kind)

    def test_same_object_in_different_properties(self):
        for subject in ("北港吊车", "Q-48"):
            body = (f"- 设备档案：{subject}使用蓝色封套。\n" +
                    "".join(f"- {key}：整理设备资料。" + "逐页登记。" * 12 + "\n" for key in KEYS[1:]) +
                    f"- 年审安排：{subject}不可使用蓝色封套。")
            self.save("星湾设备说明", body)
        self.assertFalse(self.store.context(self.codex, "设备档案")["items"])

    def test_common_word_does_not_override_direct_reference(self):
        self.assertFalse(automatic._independent_fields(
            "设备档案", "设备档案状态", "", "设备档案", "设备档案状态", {"设备", "备档", "档案"}))
        self.assertFalse(automatic._independent_fields(
            "设备档案", "用户设置", "", "设备档案", "用户设置须核对档案", {"设备", "用户"}))
        self.assertFalse(automatic._category_pairs(["设备档案"]*8, ["设备"]*8))

    def test_exceptions_and_references_still_bind(self):
        prefix = ("- 设备档案：使用蓝色封套，按月交付。\n" +
                  "".join(f"- {key}：系统和用户在发布前核对设备。" + "按月核对资料。" * 12 + "\n"
                          for key in KEYS[1:]))
        for tail in ("设备档案：改为红色封套。", "系统设置：设备档案不可外借。",
                     "用户标牌：改为引用设备档案。", "用户设置：上述内容全部作废。",
                     "所有设备字段必须先审批。", "更正：设备档案不再交付。",
                     "系统规则：该项不可交付。"):
            self.save("星湾设备说明", prefix + "- " + tail)
        self.assertFalse(self.store.context(self.codex, "设备档案")["items"])
