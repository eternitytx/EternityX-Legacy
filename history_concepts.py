"""Ephemeral topic menus for already authorized, fully screened history only.

The caller owns receipt and whole-source authorization. These labels do not
represent a claim, instruction, project assignment or recallable summary.
"""
import re
import unicodedata

from adapters.recall import learning
import agent_routing
import agent_tools
import atlas
import automatic
import managed_evidence

# Each row is one vote even when a bilingual document repeats its synonyms.
# Never emit a translation, version suffix, host/application field or free span.
_PRODUCTS = (
    "Apple Watch", "AirPods", "iPhone", "iPad", "MacBook", "Mac mini", "Vision Pro",
    "PostgreSQL", "SQLite", "Redis", "Docker", "Kubernetes", "GitHub", "Figma",
)
_DOMAINS = (
    "客户服务|客服|customer service|customer support", "售后服务|售后|after-sales service",
    "工单|support tickets", "退货|returns", "退款|refunds", "投诉|complaints",
    "物流|logistics", "供应链|supply chain", "订单|orders", "仓储|warehousing",
    "库存|inventory", "采购|procurement", "电商|ecommerce", "门店|零售|retail",
    "销量|销售|sales", "营销|marketing", "广告投放|advertising", "转化率|conversion rate",
    "预算|budget", "财务|finance", "绩效|performance review", "质检|质量检查|quality control",
    "话术|客服话术", "培训|training", "课程|curriculum", "排班|scheduling", "考勤|attendance",
    "报表|reports", "看板|仪表盘|dashboard", "数据分析|analytics", "数据可视化|data visualization",
    "数据库|database|databases", "数据迁移|data migration", "版本控制|version control",
    "知识库|knowledge base", "知识图谱|knowledge graph", "机器学习|machine learning",
    "向量检索|向量搜索|vector search", "全文检索|全文搜索|full text search",
    "语义检索|语义搜索|semantic search", "检索|搜索|retrieval", "向量|vectors",
    "索引|indexing", "缓存|caching|cache", "存储|storage", "备份|backup",
    "负载均衡|load balancing", "容器|containers", "服务器|server", "域名|domain names",
    "路由|routing", "反向代理|reverse proxy", "自动化|automation", "延迟|latency",
    "用户体验|user experience", "交互设计|交互|interaction design", "界面设计|界面|user interface",
    "图表|charts", "图标|icons", "动画|animation", "排版|typography", "布局|layout",
    "视频|video", "音频|audio", "音质|sound quality", "降噪|噪声控制|noise cancellation",
    "空间音频|spatial audio", "蓝牙|Bluetooth", "耳机|headphones|earbuds",
    "手表|智能手表|smartwatch", "表带|watch bands", "电池续航|续航|battery life",
    "电池|battery", "充电|charging", "显示器|屏幕|display", "亮度|brightness",
    "相机|camera", "摄影|photography", "镜头|lenses", "照片|photos",
    "旅行|旅游|travel", "行程|itinerary", "写作|writing", "翻译|translation",
    "质检标准", "考核|assessment", "评分|打分|scoring", "交接|handover", "客服培训",
    "验收|acceptance testing", "流程|工作流|workflow", "文案|copywriting", "模板|templates",
    "周报|weekly report", "月报|monthly report", "统计口径", "复盘", "发货|shipping",
    "导出|导入|data exchange", "同步|synchronization", "归档|archiving", "笔记|note taking",
    "接口|API", "客户端|client software", "服务端|backend", "模型|大模型|language model",
    "推理|inference", "兼容性|compatibility", "网络|network", "证书|certificates",
    "鉴权|authentication", "代理|proxy", "故障|troubleshooting", "监控|monitoring",
    "部署|deployment", "编译|构建|compilation", "性能|performance", "版本管理",
    "设计|design", "字体|fonts", "配色|color palette", "深色模式|dark mode",
    "声场校准", "光谱成像", "星轨摄影", "会议纪要|会议记录|meeting minutes",
)
_INDEX = {word.casefold(): (i, word) for i, group in enumerate(_PRODUCTS + _DOMAINS)
          for word in group.split("|")}
_MATCH = re.compile("|".join(
    r"(?<![a-z0-9_.-])" + re.escape(w) + r"(?![a-z0-9_-])" if w.isascii() else w
    for w in sorted(_INDEX, key=len, reverse=True)), re.I | re.ASCII)
_PERSONAL = re.compile(
    r"人名|昵称|住址|通讯录|联系人|收件人|家庭成员|序列号|主机名|设备编号|机器码|"
    r"个人信息|负责人|签名人|护照|病历|信用卡|银行卡|\b(?:imei|uuid|serial number|"
    r"phone number|home address|full name|personal data|social security)\b", re.I)
_VETO = (learning._REFUSAL, learning._MIXED_REFUSAL, learning._LOCAL_BOUNDARY,
         learning._NO_TRANSFER, learning._PRIVILEGED, automatic._OVERRIDE, agent_routing._DANGER)


def _blocked(raw):
    text = unicodedata.normalize("NFKC", raw)
    # Apply only to the broad numeric and slash heuristics. No value from
    # this temporary view is ever used as a model term or source of consent.
    checked = atlas._CALENDAR.sub(atlas._calendar, text)
    checked = re.sub(r"(?<=[一-鿿])/(?=[一-鿿])|(?<= )/(?= )", "、", checked)
    if (atlas.PRIVATE.search(checked) or "/" in checked
            or any(not c.isprintable() and c not in "\r\n\t" for c in text)
            or learning.blocked(raw) or learning.blocked(text) or learning._opted_out(text)
            or any(p.search(text) for p in (learning._PRIVATE, atlas.NETWORK,
                                            atlas.PATH, atlas.CREDENTIAL, agent_tools.PERSONAL, _PERSONAL))
            or re.search(r"\b(?:localhost|[a-z0-9-]+\.(?:dev|app|edu|co|uk|me|cloud))\b", text, re.I)):
        return True
    flat = " ".join(text.split())
    compact = re.sub(r"\s+", "", flat)
    return any(p.search(value) for p in _VETO for value in (flat, compact))


def concepts(note):
    """Use the title and structured fields solely for vetoes, never for labels."""
    body, title = note.get("body"), note.get("title", "")
    record = note.get("record") or {}
    if not isinstance(record, dict) or note.get("metadata"):
        return None
    fields = [title, body, *record.values()]
    if not all(isinstance(s, str) for s in fields) or not body or _blocked("\n".join(fields)):
        return None

    found = {}
    for match in _MATCH.finditer(body):
        group, word = _INDEX[match[0].casefold()]
        found.setdefault(group, word)
    # Prefer a named product and specific compounds. Substrings of an
    # already selected phrase cannot serve as independent corroboration.
    selected = []
    for group in sorted(found, key=lambda i: (i >= len(_PRODUCTS), -len(found[i]), i)):
        word = found[group]
        if not any(word.casefold() in other.casefold() for other in selected):
            selected.append(word)
        if len(selected) == 10:
            break
    if len(selected) < 2:
        return None
    card = dict(title=selected[0], body="、".join(selected[1:]))
    if not managed_evidence.cloud_safe(card):
        return None
    return card

def groups(body, fields):
    """Return co-occurring label ordinals only, never source offsets or prose."""
    labels = [fields["title"], *fields["body"].split("、")]
    menu = {_INDEX[word.casefold()][0]: i for i, word in enumerate(labels, 1)}
    found = []
    for sentence in re.split(r"[。！？!?；;\n]|[.](?=\s|$)", body):
        if len(sentence) > 180:
            continue
        ids = sorted({menu[g] for m in _MATCH.finditer(sentence)
                      if (g := _INDEX[m[0].casefold()][0]) in menu})
        if len(ids) >= 2 and ids not in found:
            found.append(ids)
        if len(found) == 6:
            break
    return sorted(found)
