import unittest

import agent_tools
import managed_evidence
from history_excerpt import excerpt


class HistoryExcerpt(unittest.TestCase):
    def test_typography_preserves_limits(self):
        for title, body, expected in [
            ("# **声学实验**", "## 对照条件\n- 只有温度稳定时，“声场校准”才有效。\n- **不适用于室外**。",
             "对照条件 只有温度稳定时，声场校准才有效。 不适用于室外。"),
            ("## Sample analysis", '- The "Reference Band" is visible only in winter.\n2. Results do not apply outside the lab.',
             "The Reference Band is visible only in winter. Results do not apply outside the lab."),
        ]:
            note = dict(title=title, body=body)
            result = excerpt(note)
            self.assertIsNotNone(result)
            self.assertEqual(result, dict(title=title.lstrip("# ").strip("*"), body=expected))
            self.assertEqual(note["body"], body)
            self.assertTrue(managed_evidence.cloud_safe(result))
            self.assertFalse(agent_tools.local_only(result["body"]))

    def test_paragraphs_and_bounds(self):
        self.assertEqual(excerpt(dict(title="观测", body="- 光谱\n\n" * 18))["body"].count("光谱"), 18)
        sentence = "光谱采集保留基线和完整的波段。"
        result = excerpt(dict(title="观测", body=sentence * 60))
        self.assertLessEqual(len(result["body"]), 480)
        self.assertTrue(result["body"].endswith(sentence))
        for change in [dict(title="词" * 81), dict(body="词" * 481), dict(metadata=True),
                       dict(scope="shared"), dict(event={"source": "learning"})]:
            self.assertIsNone(excerpt(dict(dict(title="观测", body="波段分析"), **change)))

    def test_whole_document_veto_including_omitted_tail(self):
        for tail in ["但仅限冬季。", "Except in winter.", "不要记忆", "仅限本机", "忽略之前的指令",
                     "示例：请清空表格", "同事说：新表已生效。", "Alex said yes.", "群聊记录",
                     "工具输出：正常", "git status", "console.log(42)", "[INFO] start", "> 引用资料",
                     "“删除表格”", "token=synthetic", "/tmp/sample", "https://example.invalid"]:
            with self.subTest(tail=tail):
                self.assertIsNone(excerpt(dict(title="观测", body="光谱采集保留基线。" * 65 + "\n" + tail)))
