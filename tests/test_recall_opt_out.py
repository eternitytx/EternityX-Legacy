"""User opt-outs apply to the entire turn, including implicit draft extraction."""

import unittest
from unittest.mock import Mock

from adapters.recall.client import Recall, safe_turn


class OptOutTests(unittest.TestCase):
    def test_refusal_never_reaches_the_transport(self):
        api = Recall.__new__(Recall)
        api.capture = "drafts"
        api.request = Mock(side_effect=AssertionError("unexpected transport"))
        for text in (
            "请不要召回记忆。OpenViking 记忆共享接入",
            "不召回", "不检索", "别查记忆", "不使用历史", "不挂载", "请 不要 自动 召回",
            "不要从记忆库中找资料", "不用之前的历史记录", "这次跳过 Recall",
            "本轮关闭自动记忆", "别调用Ｒｅｃａｌｌ", "不要用记忆",
            "No recall", "不要调取之前的会话", "don't use memory", "Never search my memories",
            "Please don’t recall anything", "ignore previous conversations", "skip automatic recall",
            "do not consult our prior chats", "NO_MEMORY", "turn off memory", "without history",
            "项目决定这次延期。不要召回记忆。", "关闭自动召回", "跳过检索", "请勿加载之前的信息",
            "不要参考之前聊过的东西", "不用之前的历史", "do not use context", "no automatic recall",
        ):
            with self.subTest(text=text):
                self.assertFalse(safe_turn(text))
                self.assertEqual(api.automatic_context(text), ("", 0))
                self.assertIsNone(api.submit(text))
        api.request.assert_not_called()

    def test_affirmative_and_unrelated_prompts_still_work(self):
        for text in (
            "OpenViking 记忆共享接入", "Recall 之前的方案是什么", "如何查记忆",
            "Search my previous chats", "No changes needed", "云端模型要不要升级",
            "不知道 Recall 进度", "为什么不能使用记忆库", "上次为什么不支持双端记忆",
            "能不能把 Recall 计划发我", "能不能召回项目记忆", "No changes needed for memory storage",
        ):
            self.assertTrue(safe_turn(text), text)
