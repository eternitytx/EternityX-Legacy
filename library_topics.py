"""Read-only topic paths for Studio. Only fixed labels leave this classifier."""

import re
import unicodedata
from collections import Counter
from datetime import date

# Specific workflow markers take precedence over generic stage words.
_AUDIT = (
    ("交付异常", r"误交付|错交付|漏交付|交付异常|误发"),
    ("修复与重审", r"修复|恢复|重审|重跑|补跑|补审|纠错|返工|重新审核"),
    ("多轮联合审核", r"首轮.*终审|初审.*终审"),
    ("防漏复核", r"防漏|查漏|漏检"),
    ("复检与复查", r"复检|复核|复查|二审|二次审核"),
    ("首轮审核", r"首轮|初审|首审|双线审核"),
    ("终审", r"终审|终检|最终审核"),
    ("回放与抽查", r"影子|回放|抽查|抽检"),
    ("规则与口径", r"规则|口径|标准|规范"),
    ("探需与样例", r"探需|样例|用例"),
    ("质检工具", r"工作台|工具|模型|系统|脚本"),
    ("报告与交付", r"报告|交付|汇总|发放"),
    ("批量与分片", r"批量|分片|批次|分批"),
)
_QC = re.compile(r"质检|探需|\bqc(?:s)?\b|复检|终审|防漏|审核标准", re.I)
_TOPICS = (
    ("运营与团队", "招聘与面试", r"面试|候选人|招聘|入职|简历"),
    ("运营与团队", "排班与人员", r"排班|班表|考勤|人力|休假|请假|调班|绩效|带教"),
    ("运营与团队", "报表与看板", r"看板|报数|报表|日报|周报|月报|销量|流量|客流|销售数据"),
    ("运营与团队", "客服与话术", r"话术|客服|顾客|售后|售前|转化|客户|专席|工单|投诉|\bvoc\b|服务体验"),
    ("运营与团队", "营销与活动", r"运营|营销|推广|活动|促销|比价|价格|优惠|直播|大促"),
    ("培训与学习", "语言学习", r"日语|浊音|假名|五十音|英语|词汇|日文"),
    ("培训与学习", "考试与题库", r"题库|试卷|评分|考核|考试|考题|出题|测验"),
    ("培训与学习", "培训与课程", r"培训|分享会|课程|课件|讲义|训练营|学习|教案|coach|授课"),
    ("产品与知识", "手表与穿戴", r"\bwatch\b|手表|表带|穿戴|腕表|手环"),
    ("产品与知识", "耳机与音频", r"airpods|耳机|音响|音箱|homepod"),
    ("产品与知识", "手机与平板", r"iphone|ipad|手机|平板|ios\b"),
    ("产品与知识", "产品资料", r"产品|参数|苹果|apple|知识库|知识站|机型|wwdc"),
    ("助手与模型", "记忆系统", r"openviking|recall|记忆库|记忆系统|记忆后端|资料库|长期记忆"),
    ("助手与模型", "Hermes", r"hermes"),
    ("助手与模型", "Codex 与编程助手", r"codex|qoder|cursor|claude code"),
    ("助手与模型", "模型与用量", r"模型|token|额度|用量|gpt|astra|claude|deepseek|kimi|gemini|openai|opus|luna|推理"),
    ("助手与模型", "智能体与技能", r"智能体|agent|skill|助手|提示词|\bai\b|\bmcp\b|技能|子树|工作流"),
    ("设备与网络", "网络与代理", r"网络|加速|路由|代理|反代|域名|网关|局域网|宽带|光猫|wifi|wi-fi|nginx|vpn|dns|旁路"),
    ("设备与网络", "存储与备份", r"硬盘|磁盘|存储|备份|恢复|nas\b|unraid|ssd|迁移|清理"),
    ("设备与网络", "电脑与外设", r"macbook|mac mini|macos|电脑|键盘|触控板|鼠标|显示器|屏幕|设备|外设|耳麦"),
    ("设计与内容", "摄影与图像", r"摄影|摄像|照片|图片|图像|人像|相机|镜头|修图|海报|截图|主推图"),
    ("设计与内容", "音视频与纪要", r"音频|录音|会议|转写|纪要|视频|剪辑|字幕"),
    ("设计与内容", "写作与文档", r"文档|文案|改稿|定稿|排版|发文|翻译|报告|文章|演示|ppt|编辑|写作|直发稿|稿件|公众号"),
    ("设计与内容", "界面与视觉", r"设计|界面|配色|外观|布局|视觉|图标|样式|\bui\b|原型"),
    ("软件与工程", "服务与部署", r"部署|服务|端口|发布|上线|docker|ssh|服务器|容器|证书|公网|本地运行"),
    ("软件与工程", "开发与调试", r"代码|编程|编译|构建|分支|项目|仓库|开发|调试|git|源码|接口|api|脚本|测试|bug|修复|重构"),
    ("软件与工程", "应用与工具", r"工具|应用|软件|安装|工作台|版本|插件|客户端|网站|页面|网页|站点|升级|更新|快捷|配置|功能|浏览器"),
)
_RULES = [(topic, child, re.compile(pattern, re.I)) for topic, child, pattern in _TOPICS]
_FALLBACK = {
    "助手关联资料": ("助手与模型", "关联资料"),
    "助手配置存根": ("助手与模型", "配置存根"),
    "助手运行资料": ("助手与模型", "运行记录"),
    "对象与项目": ("软件与工程", "项目档案"),
    "Codex 项目资料": ("软件与工程", "项目档案"),
    "Codex 日常资料": ("日常归档", "Codex"),
    "ChatGPT 初始资料": ("日常归档", "ChatGPT 初始导入"),
    "ChatGPT 日常资料": ("日常归档", "ChatGPT"),
    "历史事件": ("日常归档", "其他事件"),
    "偏好": ("日常归档", "使用偏好"),
    "产品参考": ("产品与知识", "产品资料"),
    "知识文档": ("产品与知识", "参考文档"),
    "历史附件": ("日常归档", "附件"),
}


def classify(category, title):
    text = unicodedata.normalize("NFKC", title[:240])
    if category == "历史质检任务" or _QC.search(text):
        default = "综合任务" if category == "历史质检任务" else "质检记录"
        child = next((label for label, pattern in _AUDIT if re.search(pattern, text)), default)
        return "质检与复盘", child
    for topic, child, pattern in _RULES:
        if pattern.search(text):
            return topic, child
    return _FALLBACK.get(category, ("日常归档", "其他资料"))


def source_day(value):
    try:
        return date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        return ""


def browse(rows, topic, subtopic, month, day, lane, offset, limit):
    """One pass over eligible metadata. Each facet omits its own selection."""
    paths, months, days, lanes = Counter(), Counter(), Counter(), Counter()
    page, total = {}, 0
    for row in rows:
        parent, child = path = classify(row["category"], row["title"])
        when = source_day(row["source_date"])
        period = when[:7] or "undated"
        matches_path = (not topic or topic == parent) and (not subtopic or subtopic == child)
        matches_time = (not month or month == period) and (not day or day == when)
        matches_lane = not lane or lane == row["lane"]
        if matches_lane and matches_time:
            paths[path] += 1
        if matches_path and matches_lane:
            months[period] += 1
            if month == period and when:
                days[when] += 1
        if matches_path and matches_time:
            lanes[row["lane"]] += 1
        if matches_path and matches_time and matches_lane:
            if offset <= total < offset + limit:
                page[row["id"]] = path
            total += 1

    tree = {}
    for (parent, child), count in paths.most_common():
        tree.setdefault(parent, {})[child] = count
    return total, page, dict(tree=tree, months=months, days=days, lanes=lanes)
