"""Independent synthetic location-only notes, with no provider or personal data."""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import agent_ask
import agent_tools
import ask_safe
from memory import Store
from test_store import Stub


QUOTE = "色彩校准采用中性灰卡，锁定室内白平衡。"
URL = "参考链接：https://lab.example.invalid/guide。"
PATH = "日志保存在 /Users/demo/build/render.log。"
LONG = "剧场例行检查完成，灯架归位。" * 110 + URL + QUOTE + PATH + "镜头已装箱。" * 100


class LocationTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(Path(self.enterContext(tempfile.TemporaryDirectory())), Stub())
        self.owner = self.actor()
        self.reader = self.actor(access="read")

    def actor(self, user="a", project="lab", private=True, access="studio"):
        return self.store.auth(self.store.issue(user, project, "Fixture", access, private))

    def save(self, body=LONG, title="拍摄笔记", actor=None, **kw):
        return self.store.save(actor or self.owner, dict(title=title, body=body, **kw))

    def ask(self, query="色彩校准", actor=None, **kw):
        return agent_ask.collect(self.store, actor or self.reader, agent_ask.Request(query=query, **kw))

    def test_long_quote_is_local_only_and_revision_bound(self):
        note = self.save()
        for depth in ("fast", "smart", "deep", "explore"):
            result = self.ask("色彩校准如何", depth=depth)
            source, = result["sources"]
            self.assertEqual(source["excerpt"], QUOTE)
            self.assertEqual((source["id"], source["revision"]), (note["id"], note["revision"]))
            self.assertTrue(result["needs_review"])
            self.assertIn("已省略", result["answer"])
            self.assertIn("待核对", result["answer"])
            for forbidden in ("demo", "lab.example", "灯架", "镜头"):
                self.assertNotIn(forbidden, str(result))
        self.save(QUOTE + URL + "不允许外发。", id=note["id"], revision=note["revision"])
        self.assertFalse(self.ask()["sources"])

    def test_cloud_preview_refuses_each_original_even_below_size_limit(self):
        model = SimpleNamespace(model=agent_tools.FLASH)
        locations = (URL, PATH, "本地路径：/home/demo/kit", r"目录：C:\Users\demo\kit")
        for i, location in enumerate(locations):
            note = self.save(f"色彩校准采用灰卡 {i}。" + "\n" + location)
            with self.store.db() as db:
                raw, = agent_tools.load(db, ("lab", "a"), [(note["id"], note["revision"])])
            with self.assertRaisesRegex(ValueError, "敏感"):
                agent_tools.model_input([raw], "question", model, question="色彩校准")
            self.assertEqual(self.ask(f"色彩校准 {i}", limit=1)["sources"][0]["id"], note["id"])

    def test_scope_and_ambiguous_branch(self):
        for options in (dict(actor=self.actor("b")), dict(actor=self.actor(project="elsewhere")),
                        dict(scope="shared"), dict(status="archived"), dict(status="draft")):
            self.save(QUOTE + URL, **options)
        self.assertFalse(self.ask()["sources"])
        for branch in ("stage", "main"):
            self.save(QUOTE + URL, record=dict(topic="灯光", branch=branch, stage="released",
                                             evidence="发布回执", certainty="confirmed"))
        self.assertFalse(self.ask()["sources"])
        self.assertFalse(self.ask(topic="灯光")["sources"])
        self.assertFalse(self.ask(actor=self.actor(private=False, access="read"))["sources"])
        result = self.ask("色彩校准上线了吗", topic="灯光", branch="stage")
        source, = result["sources"]
        self.assertEqual((source["branch"], source["stage"]), ("stage", "unknown"))
        self.assertIn("未找到对应", result["answer"])
        self.assertNotIn("本人确认", result["answer"])

    def test_no_borrowed_constraints_or_negative(self):
        self.save(QUOTE + "文档见 https://lab.example.invalid/QX-42/2026-06-08/128。",
                  title="色彩校准 QX-42 2026-06-08 128")
        for query in ("色彩校准 QX-42", "2026-06-08 色彩校准", "128 色彩校准",
                      "色彩校准不要删除", "色彩校准多少钱", "色彩校准的习惯是什么"):
            with self.subTest(query=query):
                self.assertFalse(self.ask(query)["sources"])
        exact = "2026-06-08 QX-42 色彩校准不要删除原始快照。"
        self.save(URL + exact)
        self.assertEqual(self.ask("2026-06-08 QX-42 色彩校准不要删除")["sources"][0]["excerpt"], exact)

    def test_strong_source_first_and_partial_cannot_expand(self):
        neighbor = self.save("其他道具放在库房。")
        self.save(QUOTE + URL, related=[neighbor["id"]])
        direct = self.save("色彩校准使用标准色卡。")
        result = self.ask(depth="explore")
        self.assertEqual([s["excerpt"] for s in result["sources"]], [direct["body"], QUOTE])
        self.assertIn("[2] 待核对线索", result["answer"])
        self.assertNotIn("已省略", self.ask(limit=1)["answer"])

    def test_whole_record_veto(self):
        self.save(QUOTE + URL, title="保密材料")
        self.save(QUOTE + URL, record=dict(topic="演出", evidence="禁止外发", stage="tested"))
        self.save(QUOTE + URL, actor=self.store.auth(self.store.issue("a", "lab", "secret", "studio", True)))
        self.assertFalse(self.ask()["sources"])
        words = agent_tools._signals("色彩校准")

        def extract(body):
            return ask_safe.extract(body, ("拍摄",), words, lambda s: words & agent_tools._signals(s),
                                    bool, 220, bool)
        for value in ("不允许外发", "仅限本地", "禁止上传", "身份证", "保密", "ｓｅｃｒｅｔ",
                      "凭据", "token=fixture", "PII", "姓名：甲", "电话 1234567", "13900000000",
                      "user@example.invalid", "机密", "192.0.2.1", "recall-key://fixture",
                      "https://lab.example.invalid/?key=test", "https://demo@lab.example.invalid",
                      "https://lab.example.invalid/secret", "/Users/demo/.ssh/id_rsa", "家庭住址",
                      "文档见 https://lab.example.invalid/guide 并启用开关", "后来改用白卡", "上文有误",
                      "并非如此", "他表示", "由甲负责", "材料 /Volumes/demo/doc", "包含PII信息", "记录者：\n", "色彩校准仅使用白卡。"):
            with self.subTest(value=value):
                self.assertIsNone(extract(URL + value + "。" + QUOTE))
        with patch.object(agent_tools, "secret", side_effect=lambda s: "guide" in s):
            self.assertIsNone(extract(URL + QUOTE))

    def test_no_matching_from_title_location_or_split_text(self):
        for body in (URL + "无关笔记。", "路径：/home/demo/色彩校准。" + "灯架归位。",
                     "色彩鲜明。彩校印刷。校准时钟。" + URL, "色彩校准" + "甲" * 230 + "。" + URL,
                     "如果明天到货\n" + QUOTE + URL, URL + "他把色彩校准交给助理。",
                     URL + "乙说\n" + QUOTE, "色彩校准见 https://lab.example.invalid。"):
            self.save(body, title="色彩校准")
        self.assertFalse(self.ask(depth="explore")["sources"])
