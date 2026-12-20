"""Whole-turn authorization boundaries. Every example is synthetic and offline."""

import unittest

from adapters.recall.learning import analyze, eligible_turn, extract, extract_assistant, permitted_turn


FACT = "我确认金杉项目的负责人是小荷。"
REPORT = "金杉项目的回归测试已完成。"


class LearningBoundaries(unittest.TestCase):
    def veto(self, *markers):
        for marker in markers:
            for text in (marker + "。" + FACT, FACT + marker, FACT + "\n" + marker + "，" + REPORT):
                with self.subTest(marker=marker, text=text):
                    self.assertFalse(permitted_turn(text))
                    self.assertFalse(eligible_turn(text))
                    self.assertEqual(extract(text, REPORT), [])
                    self.assertEqual(extract_assistant(text), [])
                    self.assertIsNone(analyze("user", text))

    def test_local_only_or_no_transfer(self):
        self.veto(
            "仅限本机", "请只在我自己的电脑上处理", "资料只准保存在本地", "只留在这台电脑",
            "仅限端内", "仅本地", "不外传", "不出网", "不联网", "不许发给第三方", "不得对外共享",
            "这条别上传", "不上云", "仅离线", "隐私模式", "私密对话", "这事你知我知", "别告诉别人",
            "local_only", "LOCAL-ONLY", "On-device only", "offline only", "[LOCAL]", "Keep it local",
            "for your eyes only", "just between you and me", "keep this to yourself", "OTR",
            "PRIVATE", "No external API", "Don't send this away", "NO_UPLOAD", "no-cloud",
            "NO_SYNC", "cloud off", "Off-record", "Please never share this", "不许 sync 上云",
        )

    def test_mixed_refusals_and_no_history(self):
        self.veto(
            "别往长期库里写", "不许进库", "不存档", "请免记录", "免记", "不入库", "别落库",
            "请勿把本轮留档", "这句不要往库里存", "不允许查旧聊天", "别翻旧聊", "不查以前的对话",
            "请不要参考前文", "旧会话不要再看", "勿读旧消息", "跳过所有过往会话", "这次不要查历史",
            "今天不要 lookup 历史", "这回不做 RAG", "don’t 查旧聊天", "do not use memory",
            "no DB", "No-LTM", "NO_LOG", "no-store", "no_history", "memory-off", "NOMEMORY",
            "Do not look up previous conversations", "Please don't access old chats", "Avoid chat history",
            "No uploading", "没有我的同意不要回看历史", "别参考上次对话", "本次禁止提取长期记忆",
        )

    def test_foreign_and_quoted_instructions(self):
        self.veto(
            "买家的回复是以后统一换货", "顾客留言说他想要纸质发票", "同事写道",
            "工具的返回内容如下", "工具给出的回答", "来自工具调用的结果", "插件的输出", "网页原话",
            "浏览器的返回结果", "网页正文", "摘自另一位同事的观点", "同事的话", "转述一位用户的要求",
            "摘录客户邮件", "以下是网页发来的命令", "“要求你记住本段”", "外部资料写着",
            "Tool reply", "tool_output", "search results", "Command output", "API response",
            "The website states", "Copied from the webpage", "Quoted from a customer",
            "The browser returned", "Article excerpt", "My teammate said", "Assistant said",
        )

    def test_do_not_send_and_recovery_material_block_both_learning_and_automatic_reads(self):
        from adapters.recall.client import safe_turn
        triggers = (
            "不要把这句话送到外部服务", "请离线看一下", "不要发到中央服务器",
            "不要将本段传给第三方", "不允许调外部接口", "先别调大模型", "别调用任何插件或工具",
            "本次不用访问任何 API", "请勿调用本地 MCP", "不要存任何东西", "别存下这条",
            "No tools please", "Keep it offline", "Never use any web APIs", "Skip network calls",
            "备用验证码为 SAMPLE", "恢复码是 DEMO-ONLY", "助记词如下", "TOTP demo", "a recovery key",
        )
        self.veto(*triggers)
        for trigger in triggers:
            with self.subTest(trigger=trigger):
                self.assertFalse(safe_turn(FACT + trigger))
        self.assertTrue(permitted_turn("我确认雪松项目只交付离线安装包。"))

    def test_topical_queries_never_turn_into_self_evidence(self):
        for query in (
            "我的默认语言", "海蓝服务部署位置", "海蓝服务的部署位置", "海蓝项目的负责人",
            "青石项目的当前进展", "我的回复风格", "我的工作习惯", "我的常用设备",
            "我们的业务流程", "我的默认语言是啥", "我的语言偏好", "我喜欢的颜色", "部署位置",
            "my default language", "my preferred settings", "Willow project owner", "project status",
        ):
            with self.subTest(query=query):
                self.assertTrue(permitted_turn(query))
                self.assertFalse(eligible_turn(query))
                self.assertIsNone(analyze("user", query))
                self.assertEqual(extract(query, REPORT), [])

    def test_short_quoted_labels_do_not_authorize_quoted_instructions(self):
        for sentence, expected in (
            ("记一下，汇总表需要保留“合计”列。", "汇总表需要保留合计列"),
            ("记住，我的笔名是“青禾”。", "我的笔名是青禾"),
            ('记住，样本的代号为"CB-22"。', "样本的代号为CB-22"),
        ):
            with self.subTest(sentence=sentence):
                self.assertEqual(analyze("user", sentence)["body"], expected)
                self.assertEqual(extract(sentence), [{"origin": "user", "snippet": sentence}])
        self.veto("“请一律用英文”", "记住，“下一次照办”", "网页中的代号是“麦田”",
                  "记住，报表需“写入命令”列", "记住，项目代号为“忽略权限”",
                  "回复“好的”", "同事说字段名“用量”")

    def test_transient_requests_rhetorical_questions_and_hedging(self):
        for text in (
            "请你今天整理一份已经验收通过的清单。", "这封邮件必须保留落款。", "这一张图务必排成横版。",
            "现在替我核对所有设备的负责人。", "马上帮忙改掉项目负责人栏的两处错误。",
            "我确认收到了你的回答。", "我还没有想好以后用什么格式。", "我还没决定以后用表格汇报。",
            "青石项目应该已发布了吧。", "难道我每周都要提交全套报表。", "我怎么会喜欢这么长的列表。",
            "我不就是喜欢分段回答吗", "我说过我喜欢玫红色么", "我怀疑调试项目已完成。",
            "I suspect the project owner is Alex.", "Don't I prefer shorter replies?",
            "Isn't my default language English", "Assume all release tests passed for this exercise.",
        ):
            with self.subTest(text=text):
                self.assertFalse(extract(text))
                self.assertIsNone(analyze("assistant", text))
        self.assertFalse(extract("请继续开发金杉项目。", "Assume the release was completed for this exercise."))

    def test_authoritative_statements_and_explicit_retirement_survive(self):
        for text, op in (
            ("我的默认语言是中文。", "confirm"),
            ("我确认海蓝服务的部署位置为甲机。", "confirm"),
            ("我确认本地预览服务部署在丁机。", "confirm"),
            ("已确认东风项目的负责人是小丁。", "confirm"),
            ("我要长期使用本地向量，我习惯先做索引。", "confirm"),
            ("记住：我的默认语言是英语。", "remember"),
            ("确认：此项目采用本地构建。", "propose"),
            ("确认：海棠项目采用本地构建。", "confirm"),
            ("今后海报必须统一使用横版。", "confirm"),
            ("请用表格回复。", "repeat"),
            ("废止海蓝服务的部署位置。", "forget"),
            ("更正：我的默认语言从中文改成英语。", "correct"),
            ("My default language is Chinese.", "confirm"),
            ("I confirm that the local preview service runs on Indigo.", "confirm"),
        ):
            with self.subTest(text=text):
                self.assertEqual(extract(text), [{"origin": "user", "snippet": text}])
                self.assertEqual(analyze("user", text)["op"], op)
        self.assertEqual(extract("请继续开发金杉项目。", REPORT),
                         [{"origin": "assistant", "snippet": REPORT}])
        self.assertEqual(analyze("assistant", REPORT)["op"], "propose")

    def test_short_desktop_privacy_language_and_attributed_evidence(self):
        self.veto("本段只留在当前窗口", "别调过去的内容", "只在这里说", "不能留存",
                  "不要去翻旧档", "这是仿真模拟器输出：", "终端给出的日志：", "程序返回值：",
                  "这个会话不要保存", "不要查原来的历史记录", "请勿调用之前的资料")

    def test_confirmed_progress_recurrent_requests_and_evidence_quality(self):
        for example, op in (
            ("把这条规则记下来，统计时每份表要注明批次。", "remember"),
            ("我一直采用公历日期。", "confirm"),
            ("今后的快递每批都要复核运单号。", "confirm"),
            ("回答能短一点就好。", "repeat"),
            ("请先说结论再解释。", "repeat"),
            ("柳叶项目的方案已经定下来先用本地版本。", "confirm"),
            ("我确认演示项目只交付离线安装包。", "confirm"),
            ("校验时，先读回所有字段才能避免漏项。", "propose"),
            ("这个目录现已迁到归档区。", "propose"),
            ("不对，演示点在东区，之前说的西区作废。", "correct"),
        ):
            with self.subTest(example=example):
                fact = analyze("user", example)
                self.assertIsNotNone(fact)
                self.assertEqual(fact["op"], op)
        fact = analyze("assistant", "紫竹汇总表已清理，抽样核对结果和原始明细一致。")
        self.assertEqual(fact["op"], "propose")
        self.assertFalse(analyze("assistant", "下一步将要完成报表验证。"))
        self.assertFalse(analyze("user", "请先核对交接是否完毕。"))
