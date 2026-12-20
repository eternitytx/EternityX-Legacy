"""Resolve ambiguous conversation filters on signed historical documents only.

Never authorize an operation or alter the text sent to Astra. Recognize the
object of an apparent restriction, then rerun the *entire* refusal detector on
the remainder. One unresolved clause keeps the complete revision local.
"""
import re
import unicodedata

from adapters.recall import client, learning


# A term can be part of a noun, e.g. 存储空间 or 服务端口. Only mask the
# ambiguous morpheme in the probe. A second use in this sentence still counts.
_COMPOUND = re.compile(
    r"存储(?=空间|容量|占用|设备|介质|单元|芯片)|共享(?=套餐|流量包)|分享(?=图|卡片)"
    r"|历史(?=成绩|行里|列中|最低|最高|数据库|备份目录|压缩摘要|人工状态|调用出|数据迁移)"
    r"|(?<=审计)归档|(?<=历史)归档|(?<=旧)归档(?=文件|目录|版本)"
    r"|(?<=权)限(?=控制|管理|设置|校验)|服务端(?=口)|本地(?=模型目录)|本地缓存(?=路径)"
    r"|(?<=被拦截的)外部接口(?=校验)|(?<=通用)\s*(?:AI\s*)?工具(?=套)"
    r"|(?<=已启动的)旧会话(?=不会|仍|继续)|(?<=不影响)当前会话(?=运行)"
    r"|(?<=资料库、)历史(?=图片意图|意图)|(?<=保持)不(?=变[,。;])"
    r"|(?<=并报告)缓存(?=[、,])|(?<=或无关)历史(?=编号)"
    r"|(?<=退出并)清空(?=选择|选中项|筛选项)|(?<=只要用户)本轮(?=要求|指定)"
    r"|(?<=只输出)离线(?=审核|报告|包|文件)|本次(?=(?:日报|周报|月报)未生成)"
    r"|(?<=而不是)只保存到本地(?=[。;,])", re.I
)

# The negated predicate governs an operation on a deliverable. Never treat
# 'do not store this', a bare historical reference or an unspecified tool
# restriction as such an operation.
_OPERATION = re.compile(
    r"(?:清零|清空|覆盖|割裂|删除|破坏|重置|改写|篡改)历史(?=数据|成绩|笔记|记录|人工状态)"
    r"|(?:覆盖|清空|删除)(?:原有|原|旧)?归档(?=[,。;、]|$)"
    r"|缓存(?=旧价格|旧报价|页面资源)|保存(?=明文(?:密钥|口令|密码|令牌))"
    r"|记录(?=(?:密钥|口令|令牌|密码)内容)|收录(?=问题[,。])"
    r"|保留(?=待人工复核|接待流程规范)|(?<=写成抽象总结或)提炼"
    r"|(?<=顶部不再)保留(?=[“「\"『])|(?<=改动现有)\s*[a-z]{2,24}\s*记忆(?=系统)"
    r"|(?<=不默认使用)最强模型|(?<=替代)可靠模型|(?<=质检中)模型(?=有时会)"
    r"|(?<=自行配置)\s*MCP(?![a-z])|(?<=额外调用)发送工具(?=[,。;]|$)"
    r"|(?:文件|file)\s*工具(?=重复(?:读|加载))"
    r"|(?<=不如一并)分享(?=[。;]|$)|(?<=不是)历史(?=数据迁移)"
    r"|(?<=已停止;)\s*[a-z]{2,24}\s*memory(?=\s*provider(?![a-z]))"
    r"|(?<=分开)保存(?=[。;]|$)", re.I
)

# Evidence for a scoped evaluation must occur in the same instruction.
# A document title or project keyword alone cannot qualify a generic veto.
_EVALUATION = re.compile(
    r"历史(?=\s*notes?(?![a-z])|结论|清单|图片意图|意图|模式|记忆)|"
    r"本轮(?=完整会话)|本次(?=\s*[a-z][a-z0-9_-]{1,25}\s*中已装载)|"
    r"写入(?=正式判断口径)|仅限本次(?=\s*JSON\s*的)", re.I
)
_TASK = re.compile(r"裁决|质检|首轮|终审|正式判断|判罚|装载|对比实验|图[片像]解析|审计|覆盖清单|全量结论|推测补齐|正式报告")
_PERSONAL = re.compile(
    r"(?:我的|本人|我们|你我|私人|个人|这[条份段篇]|本文|本条|本段|此条|此文|该条|"
    r"聊天记录|对话记录|长期记忆|对话历史|聊天历史|本机处理|本地处理|云端|第三方)"
)


def _evaluation(m):
    text = m.string
    left = re.split(r"[。;!?\n]", text[max(0, m.start()-90):m.start()])[-1]
    right = re.split(r"[。;!?\n]", text[m.end():m.end()+90])[0]
    if _PERSONAL.search(left + right):
        return m[0]
    if m[0] == "仅限本次":
        field = re.match(r"\s*JSON\s*的\s*[\x60a-z_]", right, re.I)
        return "◇" if left.endswith("采集") and field else m[0]
    if not _TASK.search(left + right):
        return m[0]
    if m[0] == "历史" and not re.search(
            r"(?:加载|引用|沿用|修改|依据|凭|使用|完整|未装载|复核|不重复|正式报告)[^。;!?\n]{0,38}$", left):
        return m[0]
    return "◇"


_CONDITIONAL = re.compile(
    r"(?:若|如果)(?:用户)?要求只输出(?:纪要|报告|文档)正文、"
    r"不调用工具或不保存,(?:应|必须)严格遵守"
)


def remaining(text, refused):
    """Return only a closed diagnostic. No source fragments leave the gate."""
    normal = unicodedata.normalize("NFKC", text)
    probe = _CONDITIONAL.sub("◇", normal)
    probe = _EVALUATION.sub(_evaluation, probe)
    probe = _OPERATION.sub("◇", probe)
    probe = _COMPOUND.sub("◇", probe)
    if probe != normal and not refused(probe):
        return ""
    compact = re.sub(r"\s+", "", probe)
    if client._NO_EXTERNAL_ZH.search(compact) or client._NO_EXTERNAL_EN.search(probe):
        return "scope_tools"
    if client._NO_RECALL_ZH.search(compact) or client._NO_RECALL_EN.search(probe):
        return "scope_history"
    if learning._REFUSAL.search(probe) or learning._MIXED_REFUSAL.search(probe):
        return "scope_write"
    return "scope_local"
