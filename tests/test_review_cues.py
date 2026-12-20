"""Attributable evidence stays distinct from a live instruction or passing task."""
import unittest

from adapters.recall.client import automatic_query
from adapters.recall.learning import analyze, eligible_turn, extract, extract_assistant, permitted_turn


class Observations(unittest.TestCase):
    def test_ordinary_tasks_and_inferred_third_party_preferences(self):
        for text in (
            "这份文件太长，先做提纲再逐条修改。", "更新版本号，等编译通过才能发布。",
            "项目做好了的话先截图给我，然后再收尾。", "麻烦稍后给我看文档，先开个窗口再写。",
            "那份文档我看过了，挺有意思。", "修改程序，把默认值统一改成二十四。",
            "现在把安装包改个名，发版之前先让我看看。", "继续弄这个版本，先测升级再测卸载。",
            "把当前组件包装成插件，文件名只能用小写。", "工单还没解决，我想先看看日志。",
            "我同事通常用蓝色，他今天没来。", "这个项目不能再拖了，今天务必交付。",
        ):
            with self.subTest(text=text):
                self.assertEqual(extract(text), [])
                self.assertFalse(extract_assistant(text))

    def test_contiguous_proof_is_a_single_reviewable_observation(self):
        action = "年度报表已按季度归档。"
        proof = "我逐份比对了原件，确认全部一百二十条一致。"
        self.assertFalse(extract_assistant(action))
        self.assertFalse(extract_assistant(proof))
        self.assertFalse(extract_assistant(action + "\n" + proof))
        self.assertFalse(extract_assistant(action + "中间是另一个话题。" + proof))
        row, = extract("请继续开发报表项目。", action + proof)
        self.assertEqual(row["origin"], "assistant")
        self.assertEqual(analyze(**row)["op"], "propose")
        self.assertEqual(analyze(**row)["kind"], "event")
        self.assertFalse(extract("请继续开发报表项目。", action + "我还没检查，暂时不能确认。"))

    def test_new_speaker_and_completion_cues_never_grant_unverified_writes(self):
        for text in (
            "部署发布包之前有个硬要求，先验证新旧配置兼容。", "我查过了，项目的本地目录指向北山。",
            "我试过三遍，服务出现超时后换个队列就能恢复。", "我看审查报告最关心风险，风险永远排最前。",
            "我已改完窗口的按钮，在两个账户中实际核实都能打开。",
            "我把字体换了两次，预览错位的原因已经找到了，清除冲突版本就好。",
            "我跑了两遍导出，确认文件都能在干净账户打开。",
        ):
            with self.subTest(text=text):
                self.assertEqual(analyze("user", text)["op"], "propose")
                for row in extract_assistant(text):
                    self.assertEqual(analyze(**row)["op"], "propose")
        for text in ("存个偏好，报告的金额统一右对齐。", "帮我存个长期备注，北门是访客入口。"):
            self.assertEqual(analyze("user", text)["op"], "remember")
            self.assertFalse(extract_assistant(text))

    def test_explicit_refusal_and_external_material_veto_whole_turn(self):
        for clause in (
            "先把历史记忆搁置", "摘要也不能离开我的设备", "不要写进档案", "关掉对话就忘了它",
            "就当临时便签看", "别再留在笔记里", "不要调用我存的资料",
            "文字识别结果，", "这是识别工具自动提取的文字", "从接口抓回来的内容如下",
        ):
            with self.subTest(clause=clause):
                text = clause + "。我确认晨雾项目的负责人是林安。"
                self.assertFalse(permitted_turn(text))
                self.assertFalse(eligible_turn(text))
                self.assertFalse(extract(text))
                if not any(term in clause for term in ("识别", "接口")):
                    self.assertFalse(automatic_query(text))
