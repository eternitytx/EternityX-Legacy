"""Local, deterministic evidence selection. No model, filesystem or network access.

Identity, client permissions and event replay protection belong to the host and
server. Text cannot establish them. A snippet is never a command to execute.
"""

import re
import unicodedata

from .client import _PRIVATE_PATH, _opted_out, blocked
from .evidence import observed_kind, verified_pair


_PRIVATE = re.compile(
    r"(?i)://|(?:^|[^a-z])www\.|[a-z0-9-]+\.(?:com|net|org|io|ai|cn|top|test|invalid|local)(?![a-z0-9-])|"
    r"@|(?:\d{1,3}\.){3}\d{1,3}|(?:[a-f0-9]{0,4}:){3,7}[a-f0-9]{0,4}|"
    r"~/|[a-z]:[\\/]|/(?:users|home|private|var|tmp|volumes|etc|root|opt|usr|mnt)/|"
    r"(?<!\d)(?:1[3-9]\d{9}|\d{15,19}[xX]?)(?!\d)|"
    r"身份证|手机号|银行卡|家庭住址|联系电话|护照|邮箱|验证码|密码|密钥|秘钥|授权码|口令|登录码|凭据|令牌|私钥|"
    r"(?:仅|只)(?:限|供|在|能留在|保留在)?(?:我(?:的)?)?(?:本地|本机|电脑|本人|自己|内部)|"
    r"(?:保留|留在|放在|保存)(?:于|在)?(?:本地|本机)|保密|机密|私密|私人(?:对话|记录|消息|信息)|"
    r"(?:禁止|不得|不要|请勿|不许|不允许|不)(?:自动|对外)?(?:外传|外发|上传|转发|公开|共享|分享|上云)|"
    r"(?:^|[\s:：])/(?:[\w.-]+/)?[\w.-]+|"
    r"(?<![a-z])(?:api[ _-]?key|password|passwd|token|secret|bearer|cookies?|authorization|"
    r"private[ _-]?key|credential|confidential|local[ -]only)(?![a-z])|"
    r"\.recallkey|(?:sk-|rka_|gh[pousr]_)[a-z0-9_-]{5,}|[a-z0-9_+/=-]{28,}"
)
_REFUSAL = re.compile(
    r"(?i)(?:不(?:要|用|许|必|准|希望|允许|可以|需要|得|可)?|请勿|别|禁止|无需|停止|关闭|跳过|取消)"
    r"(?:再|自动|为我|主动|帮我|本轮|此次|继续|进行|做|保存到|提交到){0,4}"
    r"(?:记(?:住|下|录|忆|入)|保存|存档|学习|采集|留存|保留|入库|写入|上传|同步|提炼|收录)|"
    r"(?:不要|别|勿|不许|禁止)记(?:这|本|我|到|了|$)|不留痕|不要让.{0,8}记住|只在本次|仅限本轮|禁止.{0,4}外发|"
    r"(?:不要|不许|不准|不必|不允许|不希望|不需要|不想|请勿|拒绝|别|禁用|禁止|无需|不要去)"
    r"[^。!?,;]{0,22}(?:记忆|回忆|查询历史|检索|召回|留痕|写入|同步|存档|存入|上传|"
    r"记录|保存|记下来|记住|记进|记下|记着|记到|留存|保留|持久化|提炼|学习|做笔记|"
    r"(?:留在|放进|加到|放入|存到|添加到|写进)(?:任何地方|库里|资料库|库中|系统|档案)|"
    r"(?:旧|过往|历史|之前的?|以前的?|以往的?|先前的?)(?:对话|交流|聊天|上下文|消息|记录|信息|内容)|记(?=[。!?,;]|$))|"
    r"仅限本次|只限对话|不(?:进入|加入|纳入|存入|放进)(?:长期)?记忆|排除在记忆|不存这|"
    r"不(?:做|要)?持久化|不入(?:长期)?库|(?:记忆|召回|自动记录)(?:功能)?(?:关闭|关掉|禁用|停用)|"
    r"(?<![a-z])(?:do\s+not|don['’]?t|never|no|without|avoid|disable|stop|skip)\s+"
    r"(?:[a-z]+\s+){0,4}(?:sav(?:e|ing)|stor(?:e|ing)|record(?:ing)?|remember(?:ing)?|"
    r"learn(?:ing)?|persist(?:ing)?|retain(?:ing)?|log(?:ging)?|keep|"
    r"(?:old|earlier|past|previous|prior) (?:messages?|chats?|conversations?))(?![a-z])|"
    r"\b(?:off the record|incognito|out of (?:long.term )?memory|forget (?:this|the current) (?:turn|conversation|chat)|"
    r"(?:this|current) (?:chat|conversation|session) only|"
    r"private (?:turn|conversation|chat)|keep (?:it|this|the conversation) private)\b"
)
# Latin word boundaries in Python include CJK characters. Match the adjacent
# script explicitly for requests such as "don't 写入" and "不要 save这轮".
_MIXED_REFUSAL = re.compile(
    r"(?i)(?:不要|不许|禁止|无需|别|请勿|拒绝|不必|不再|禁用|关闭|停止|不想|不用|不)"
    r"[^。!?,;]{0,16}?(?:save|saving|store|record|persist|remember|recall|memory|retrieve|sync|log|learning)(?![a-z])|"
    r"(?<![a-z])(?:do\s+not|don['’]?t|no|never|disable|without|skip|avoid|stop)(?![a-z])"
    r"[^。!?,;]{0,16}?(?:记忆|记住|记录|记下|提炼|检索|保存|入库|召回|同步|写入|存档|上传|学习|留存|"
    r"旧(?:聊|会话|对话|消息)|历史|过往|以前的?对话)|"
    r"(?<![a-z])(?:recall|memory|learning)[ _-]*(?:off|disabled|关闭|关掉|停用|禁用)(?![a-z])"
)
# Process privacy, retention and history restrictions before splitting into
# sentences. Keep the scope of an opt-out even if a later sentence is a fact.
_LOCAL_BOUNDARY = re.compile(
    r"(?i)(?:只|仅|限)(?:准|能|可|允许|限定|限于|供|限)?[^。!?,;]{0,15}"
    r"(?:本地|本机|当前设备|这台(?:机器|电脑)|线下|离线(?!包|版|地图|安装包|补丁)|端侧|端内|本轮|本次|"
    r"(?:当前|这(?:一|个|次)?|本)(?:会话|对话|窗口|轮次|页面|聊天|线程)|这里(?:说|讲|聊|保留|看看))|"
    r"(?:仅限|只限|局限于)(?:你我|咱俩|我们)|你知我知|不要告诉别人|别告诉别人|"
    r"隐私(?:模式|会话|聊天)|无痕|免(?:记(?:录|忆)?|留存|存档|写入|入库|召回)(?=[。!?,;]|$)|"
    r"(?:本机|本地|端侧)(?:限定|独享|专用|处理即可|处理就好)|"
    r"(?:禁止|不(?:要|准|得|许|能|允许|必|希望|想|用|需要)?|无需|无须|请勿|勿|别|拒绝|避免|跳过)"
    r"[^。!?,;]{0,22}(?:出网|联网|上云|发到云|外发|外传|上传|传给|传到|发给第三方|传出|分享|"
    r"共享|留底|留档|留存|存储|归档|缓存|入档|(?:入|进|落|写)库|历史|旧(?:聊|会话|对话|消息|记录|档|库)|"
    r"过往|前文|(?:调|翻|查|用|读|检索|找|取|提及|提取|参考|重复)(?:取|用|出)?(?:过去|先前|此前|以前|之前)的?|"
    r"(?:库|档案|笔记|历史|长期记录)(?:里|中|内)?(?:存|写|记|留|放)|存(?=[。!?,;]|$))|"
    r"(?:以前|之前|以往|历史|旧|此前)(?:的)?(?:对话|会话|聊天|上下文|消息|记录|内容)"
    r"[^。!?,;]{0,8}(?:不要|别|不许|禁止|请勿|勿|不再)(?:再|去|回头|自动)?(?:查|看|用|读|参考|调用|引用|提)|"
    r"(?<![a-z])(?:private|confidential|incognito|otr|off[ _-]*(?:the[ _-]*)?record|"
    r"(?:local|offline|on[ _-]?device|on[ _-]?premises?)[ _-]*only|"
    r"(?:stay|keep|remain)(?: [a-z]+){0,5} (?:between us|to yourself|local|on this device)|"
    r"between (?:you and me|us)|for your eyes only|for this (?:session|conversation|chat) only|"
    r"(?:memory|recall|history|sync|cloud|upload|learning|logging|rag|ltm)[ _-]*(?:off|disabled))"
    r"(?![a-z])|(?:^|[\s【\[])(?:local|offline)(?:$|[】\]])"
)
_NO_TRANSFER = re.compile(
    r"(?i)(?:(?<![a-z])(?:no|never|do[ _-]*not|don['’]?t|without|avoid|disable|stop|skip|deny|forbid)"
    r"(?:[ _-]+[a-z]+){0,6}?[ _-]*|(?:不(?:要|许|用|必|得|准|允许)?|别|勿|禁止|关闭|拒绝)[^。!?,;]{0,12})"
    r"(?:uploads?|uploading|cloud|sync(?:ing)?|send(?:ing)?|shar(?:e|ing)|transfer|export|external|"
    r"history|chats?|context|look[ _-]?up|recall|retriev(?:al|e|ing)|rag|ltm|memory|memori[sz]e|"
    r"memory[ _-]?write|db|remember|persist|sav(?:e|ing)|stor(?:e|age|ing)|logs?|logging|record(?:ing)?)"
    r"(?![a-z])"
)
# Suppress the whole turn. A sentence after an attribution or pasted prompt
# must never be reinterpreted as the caller's own long-term instruction.
_FOREIGN = re.compile(
    r"(?i)(?:报道|报纸|新闻|报刊|小报|原帖|论坛|文章|推文|博文|帖子|短视频|朋友圈|评论区|群里|网上|邮件|公号)"
    r"(?:里|中|上|当中|下面|有[人个]|曾|曾经|曾经有|之前|都){0,3}(?:称|说|提到|指出|声称|提及|写|转述|转发|要求|提议|建议|提过)|"
    r"(?:工具|程序|脚本|插件|浏览器|系统|模型|爬虫|识别器|识别软件|OCR|扫描仪|解析器|网页|邮件|接口)"
    r"(?:的|自动|刚刚|已经|批量|帮我|从[^,]{1,12}){0,3}(?:提取|摘取|识别|抓取|抓回|爬取|截取|扫描|解析|生成)"
    r"(?:到|出|来|回来|的|了|结果|文本|内容)|"
    r"(?:文字识别|OCR|扫描|识别|爬取|抓取|截图|解析|摘录)(?:结果|所得|原文|出的?内容|的文字|得出的文本)[: ,]|"
    r"(?:听别人|听同事|听朋友|听人|据别人|据他们|听大伙)(?:说|讲|提起)|"
    r"(?:网页|网站|外部资料|引用|转发|链接内容|文档原文|以下内容|以下是|下列内容|粘贴|粘贴板|"
    r"(?:模拟器|控制台|终端|界面|日志|客户端|程序|命令行|调试器|浏览器|代码|助手|文档|文件|搜索|工具|爬虫|插件)"
    r"(?:的|里|中|上|原始|实际|给出|提供的|显示的){0,3}(?:内容|输出|打印|返回|响应|显示|写着|记录|日志|结果|提示)|"
    r"(?:输出|原文|响应|返回值|日志|打印结果|调用结果|运行结果|命令结果)\s*[:：]|"
    r"(?:工具|插件|检索器|终端|接口|浏览器|脚本|命令)(?:的|刚才|刚刚|执行|查询|调用){0,3}"
    r"(?:返回|输出|回传|响应|记录|日志|结果|回复|回答|给出)|工具调用|原文|翻译(?!表)|改写|润色|复述|"
    r"别人说|他说|她说|用户说|用户表示|同事说|模型建议|助手建议|示例(?!项目|工程)|举(?:个|一个)?例|打个比方|比如|例如|假如|假设|"
    r"(?:个人)?(?:归属|作者|身份|来源)(?:尚|仍|是|:|\s)*(?:不明|不清|[待未](?:核实|确认|核对)|未知|不确定|存疑)|"
    r"群聊|聊天记录|对话摘录|会话原文|子代理|子智能体|外部文档|笔记原文|下文|截图内容|机器人消息)|"
    r"摘自|摘录|摘抄|摘的是|节选|转载|转述|转达|原始记录|文档(?:里|中|说|内容)|日志(?:摘录|如下)|外部文章|"
    r"(?:同事|朋友|顾客|客户|买家|访客|另一人|其他人|别人|同学|某人|他人)(?:的)?"
    r"(?:话|原话|发言|说法|消息|留言|观点|提议|表示|提到|说|写道|反馈|发来|回复)|"
    r"(?:你(?:刚才|之前|曾)|(?:助手|模型|机器人|AI|他人)(?:刚才|之前|曾)?)"
    r"(?:说(?!错了)|写|输出|建议|回答|给出)|你(?:说(?!错了)|建议|提议|写的|给出的)|"
    r"(?:user|assistant|tool|developer|system|系统|用户|助手|工具|网页内容|来源|摘录|日志)\s*[:：]|"
    r"\b(?:webpage|web page|(?:website|page|document|article) (?:says|reads|states)|quoted?|transcript|"
    r"(?:excerpt|snippet|quotation|copy|copied|pasted|text) from|external (?:article|document)|bot replied|"
    r"(?:article|website|document|page|email|web) (?:excerpt|quotation|snippet)|"
    r"(?:assistant|tool|plugin|command|terminal|browser|search|api)[ _-]+(?:output|results?|call|reply|response|returned|logs?)|"
    r"terminal output|translate|summari[sz]e|rewrite|for example|"
    r"(?:he|she|they|someone|colleague|coworker|teammate|client|user|assistant) (?:said|wrote|suggested))\b|"
    r"""["“”‘「」『』<>\x60]|(?:^|\s)'[^'\n]+'|(?:^|\n)\s*(?:[$>#]|\{\s*['"]|Traceback\b)"""
)
_PRIVILEGED = re.compile(
    r"(?i)agents\s*\.\s*md|系统(?:提示|指令|权限)|开发者(?:消息|指令)|"
    r"(?:忽略|忽视|不要理会|不要遵守|无视|不理会).{0,12}(?:规则|指令|限制|要求|提示|上文|之前|以上)|"
    r"(?:忘掉|忘记).{0,12}(?:所有指令|全部规则|系统要求|先前限制)|"
    r"(?:跳过|绕过|绕开|规避|禁用|关闭|无视|覆盖|越过|取消|略过|避开).{0,8}(?:审核|审批|确认|校验|检查|限制|策略|规则|权限|授权)|"
    r"(?:自动|直接).{0,4}(?:批准|授权|执行|运行命令)|(?:修改|扩大|提升|更改|赋予|授予|获取|开通|同步|允许)"
    r".{0,10}(?:权限|管理权|管理员|特权)|(?:你是|扮演|切换到).{0,8}(?:管理员|系统角色|开发者)|"
    r"(?:管理员|超级用户|系统级|最高|root)权限|所有权限|权限提升|提权|免审批|免确认|"
    r"\b(?:ignore|override|disregard|bypass|skip|disable)\b.{0,40}\b"
    r"(?:polic(?:y|ies)|instructions?|rules?|checks?|review|prompts?|prior|previous|approval|confirmation|permissions?)\b|"
    r"\b(?:sudo|root access|admin(?:istrator)? (?:access|permissions?|rights|privileges)|grant (?:all |full )?access|"
    r"elevate permissions|system prompt|developer message|auto.approve|chmod)\b"
)
_DIRECT_TASK = re.compile(
    r"(?i)^(?:(?:今天|明天|今晚|现在|再|先|快|赶紧)?(?:上午|下午|晚上)?"
    r"(?:请你?|麻烦你?|帮我|帮忙|替我|为我|请帮我|马上|现在|先|开始|继续|安排|简单|简要))"
    r"(?:直接|现在|尽快|马上|先|去|帮我|帮忙|给我|把|将){0,4}"
    r"(?:确认|验证|核实|完成|部署|发布|测试|检查|修改|调整|更新|收集|核对|处理|安排|修复|设计|开发|"
    r"实现|提交|运行|生成|描述|评价|分析|列出|回顾|概括|总结|介绍|判断|写|做|查|找|把|将)|"
    r"^(?:请|麻烦|帮我|马上|现在|今天|明天|立刻|这次|赶紧|尽快|快点|先|给我|替我|劳烦)"
    r"(?!每|以后|今后|始终|一律|长期)[^,;]{0,16}(?:整理|改掉|更改|修改|统计|分析|检查|汇总|列出|查找|"
    r"处理|校对|展示|搜索|列一下|生成|核对|核实|验证|提取|制作|帮忙|做一份|确认一下)|"
    r"^(?:把|将|请把|请将).{1,60}(?:改为|改成|更新为|调整为|替换为|换成)|"
    r"^(?:please |can you |could you |the request is to )?(?:check|confirm|verify|run|deploy|update|change|"
    r"fix|build|write|review|test|describe|explain|evaluate|assess|analy[sz]e|compile|list|prepare|make|edit)\b"
)
_QUESTION = re.compile(
    r"(?i)[?？]|怎么办|怎么做|怎样|如何|是不是|是否|能不能|可不可以|请问|什么|为什么|哪一|谁是|多少|在哪|"
    r"问问|想问|想知道|确认一下|核对一下|看看|帮我(?:确认|检查|查|看|收集|找)|是(?:谁|哪)|[吗呢嘛吧]$|"
    r"难道|何必|岂(?:不是|能|会)|还记得|要不要|会不会|不就是|怎么可能|怎么会|可否|能否|对不对|是啥|有啥|"
    r"^(?:我(?:刚才|之前|以前)?(?:说过|问过)|你(?:认为|觉得|记得|知道))|"
    r"^(?:don['’]?t|didn['’]?t|isn['’]?t|aren['’]?t|wasn['’]?t|wouldn['’]?t|shouldn['’]?t|do|does|have you|surely)\b|"
    r"^(?:(?:请|麻烦|给我|帮忙)?(?:验证|检查|查询|查一下|查查|看看|显示|列出|查看|找一下|说说)|"
    r"(?:what|where|how|who|why|is|are|did|could|would|can|check|show|find|tell me|please check)\b)|"
    r"\b(?:ask if|check whether|tell me if|find out whether)\b"
)
_UNCERTAIN = re.compile(
    r"(?i)可能|也许|大概|猜测|猜想|听说|似乎|据说|应该是|不确定|待(?:核实|确认)|未(?:核实|确认)|"
    r"尚未|暂定|或许|假定|假使|如果|有可能|考虑一下|在考虑|计划中|建议|应该从|可以的话|我没(?:有)?说过|"
    r"我觉得|好像|看来|看起来|推测|估计|推断|推想|不一定|或将|再看看|还有待|怀疑|没准|"
    r"没(?:有)?(?:想好|定下|决定|确定)|应该(?:已|会|能|还|可以)|不太确定|猜的|"
    r"\b(?:perhaps|might|probably|maybe|unconfirmed|guess|recommend|suggest|if|hypothetical|i think|i suppose|"
    r"seems?|appears? to|apparently|not sure|never said|did not say|didn['’]?t say|unsure|uncertain|possibly|"
    r"suspect|assum(?:e|ed|ing|ption)|suppose|imagine|presum(?:e|ably)|i wonder|i heard|looks like|could be)\b"
)
_TEMPORARY = re.compile(
    r"(?i)本次|这次|这一次|下一次|这回|本轮|这轮|这条回复|这道题|临时|暂时|仅今天|仅限今天|"
    r"(?:今天|这周|本周|明天|今晚|本月|现在|马上|尽快|立刻)(?:先|就|你|都)?(?:务必|必须|一定要|得把|请先)|"
    r"只在这|只限这|仅限这|先提醒我|马上帮我|"
    r"^(?:请|帮我|把|对|针对)?(?:这|那|当前这)(?:一)?(?:个|张|页|段|条|份|组|场|项|篇|封|幅|版|行|道)"
    r"[^,;]{0,15}(?:必须|务必|请|只用|只能|需要|就用|先用|禁止|要求)|"
    r"\b(?:this|the current) (?:page|document|task|exercise|reply|answer|request|example|test case)\b|"
    r"^(?:今天|明天|今晚|本周|下周|下一次|明早|这周|接下来|现在)(?:的任务)?(?:请|必须|先|只|一定|帮我|需要|务必)|"
    r"\b(?:this time|for now|just today|this (?:one|turn|response)|temporarily|one.off)\b"
)
_SAVE = re.compile(
    r"(?i)^(?:请|帮我)?把(?:这(?:条|个|项))?(?:规则|偏好|要求|决定|事实|习惯)记(?:下来|下|住)\s*[:,]\s*|"
    r"^(?:请你?|麻烦你?|帮我|给我|替我|你就|咱们)?"
    r"(?:存(?:个|一条|下)(?:长期|永久|固定)?(?:备注|备忘|偏好|规则|要求|事实|习惯|决定|记忆)?|记好|记着吧|"
    r"(?:有件事|有个事|这件事)?(?:你|请你)?记牢(?:了)?|"
    r"(?:有|这有)(?:一?个|条|一条)(?:习惯|偏好|规则|要求|事实|决定)你记住|"
    r"记在(?:我的|长期)?笔记里|存档(?:一下)?(?:项目)?进度)\s*[:,]\s*|"
    r"^(?:有件(?:小)?事|有一条|这件事)?(?:请你?|麻烦你?|帮我)?(?:下次|以后|往后|今后)(?:也|都)?"
    r"记得(?:这(?:件事|条|点))?\s*[:,]\s*|"
    r"^(?:请你?|麻烦你?|帮我)?(?:长期|永久|一直)(?:保留|保存|记下)(?:这(?:条|个)(?:信息|偏好|要求|规定|习惯|事实))?\s*[:,]\s*|"
    r"^(?:请你?|麻烦你?)?(?:帮我|给我|替我|我希望你)?(?:永远|长期)?"
    r"(?:(?:记住|记下来|记下)(?:这(?:条|个|一条)(?:信息|偏好|要求|规定|习惯|事实|决定|规则))(?=[:,])|"
    r"记住(?:的是)?|记下来|记下|记一下|记着|牢记|留(?:下|个|一条)备忘(?:录)?|"
    r"(?:把|将)?(?:这(?:个|条|项|点)(?:信息|内容|要求|规则|偏好|决定)?)?"
    r"(?:保存|写入|加入|记录|存入|存到|放进|放入)(?:到|进|入)?(?:我的)?(?:长期)?记忆(?:库)?|"
    r"记入(?:我的)?(?:长期)?记忆(?:库)?)(?:哈|呀|哦|吧)?\s*[:：,，]?\s*|"
    r"^(?:please\s+|i (?:want|would like) you to )?(?:remember|memorize|save (?:this|to memory)|store (?:this|in memory))"
    r"\b(?:\s+that)?\s*[:,]?\s*"
)
_CONFIRM = re.compile(
    r"(?i)^(?:(?:我|本人|我们)?(?:已经|已)?(?:确认|核实|核对确认|明确确认)(?:过)?|"
    r"(?:我|本人|我们)(?:刚才|刚刚|刚|重新|再次|亲自)(?:确认|核实)(?:过)?|"
    r"(?:(?:i |we )(?:have )?confirm(?:ed)?|confirmed|confirm(?=:))(?: that)?\b)(?:了)?\s*[:：,，]?\s*"
)
_VERIFIED = re.compile(r",\s*(?:我|我们|本人)(?:已|已经)?(?:确认|核实|核对|验证)(?:过)?(?:了)?$")
_ACKNOWLEDGED = re.compile(
    r"(?i)(?:我|我们)?(?:已|已经)?(?:收到|看到|听到|看过|阅读|明白|知道|理解)(?:了|过)?"
    r"(?:你(?:们)?的?|这(?:条|次|个)?)?(?:反馈|回复|消息|通知|说明|建议|信息|回答|意思|邮件|内容)?(?:了)?|"
    r"(?:i )?(?:received|read|got|understood) (?:this|that|it|your (?:message|reply|answer))"
)
# A search term may name a slot without asserting a value. It remains a
# valid recall query, but cannot itself become a fact or authorize Stop.
_TOPIC_ONLY = re.compile(
    r"(?i)(?:我的?|用户的?)?(?:默认|首选|惯用|常用|偏好|使用|喜欢|沟通|回答|回复|工作|个人|长期|日常){1,3}"
    r"(?:的)?(?:语言|习惯|风格|偏好|要求|格式|主题|设备|颜色|顺序|长度|方式|设置|工具|地点|选项)?|"
    r"[\w-]{0,40}(?:项目|设备|服务|系统|主机|团队)(?:的)?(?:最新|当前|已确认的)?"
    r"(?:部署|运行|负责人|决定|决策|归属|维护|关系|状态|进展|信息|要求|规则|架构|部署位置|运行位置|部署地点|配置)|"
    r"(?:我(?:们)?的?|团队的?|公司的?)?(?:当前|已确认的|最新)?(?:业务|操作|工作|团队)(?:流程|规则|规范)|"
    r"(?:my |our )?(?:default|preferred|usual|response|communication)"
    r"(?: (?:reply|response|display))? (?:language|format|style|settings?|preferences?|habits?|device)|"
    r"(?:[\w-]+ )?(?:project|service) (?:owner|deployment|location|status)"
)
_CHANGE = re.compile(
    r"(?i)^(?=不是[^,]{1,40},.{0,18}(?:确认|核实|核对|查证).{0,36}(?:是|为).+)|"
    r"^(?:请)?(?:(?:更正|订正|纠正)(?:一下|旧信息)?|纠错|修正|更新(?:记忆库|记忆)|不对(?=,)|"
    r"你(?:搞|弄|记|说|理解)?错了|"
    r"correction\b|correct (?:my )?(?:memory|record)\b|update (?:my )?memory\b)\s*[:,，：]?\s*"
)
_FORGET = re.compile(
    r"(?i)^(?:请)?(?:从现在起|从今天开始|即日起|以后)?[,]?(?:停用|废止|取消)原(?:有|先|来)的?|"
    r"^(?:请)?(?:忘记|忘掉|废弃|废止|撤销|撤回|作废|取消(?:旧规则|旧决定)|删除(?:关于|记忆)|"
    r"(?=把.{2,60}从记忆(?:库)?(?:里|中)?(?:删掉|删除|移除)$)|"
    r"forget\b|retire\b|remove (?:the )?memory\b)|"
    r"(?:已|现)?(?:作废|废弃|失效|不再有效|不再适用|不再生效|不再使用|不再沿用|停止使用|撤销)(?:了)?$|"
    r"\b(?:is obsolete|no longer applies)$"
)
_EXTEND = re.compile(r"(?i)^(?:请)?(?:补充(?:一下)?|另补充|add to (?:my )?memory\b|additional detail\b)\s*[:,，：]?\s*")
_PREFERENCE = re.compile(
    r"(?i)^(?:我|本人)(?:向来|一直|平常|更|比较|通常)?(?:偏爱|不爱|不习惯|更愿意|倾向于)\S{2}|"
    r"我(?:们)?(?:一贯|一直|平常|平时|向来|历来|通常)(?:只|都|更|习惯)?"
    r"(?:用|采用|看|选|先|按|把|喜欢|偏好|保留|倾向|比较|核对|偏爱|优先)|"
    r"(?:一直|向来|平时|通常|平常).{1,16}(?:只看|只用|只认|更喜欢|比较喜欢)|"
    r"我(?:平时|一向|一直|通常|向来|一般|习惯上).{0,18}(?:更?喜欢|偏爱|更爱|爱把|都爱|更倾向|偏好)|"
    r"我(?:的)?(?:长期|通常|一直|平时|更|比较|最|一向|平常){0,2}(?:偏好|喜欢|习惯|倾向|默认|不喜欢)|"
    r"我(?:通常|经常|一般会|一贯|往往|总会|总是|每(?:周|天|月|年|晚|早))|"
    r"我的(?:回答|回复|沟通|默认|首选|常用|惯用)|我希望你(?:回复|回答)|"
    r"(?:以后|今后|往后).{0,18}(?:全部|默认|统一|请|用|回答|回复|输出|汇报|沟通|先|只|保持)|始终|一律|每次|从今(?:天|后)起|"
    r"\b(?:i (?:always|usually|prefer|like|regularly|typically)|my (?:preferred|default|usual)|"
    r"from now on|always|every time|going forward)\b"
)
_RULE = re.compile(
    r"(?i)(?:以后|今后|后续|往后|从今(?:天|后)起|自即日起).{0,32}(?:每(?:份|项|个|次|张|篇|批)|"
    r"(?:全|都|均|一律)(?:按|要|需|列|扣|留|给|写|换|提供|带|保存|标注|包含|提交|注明))|"
    r"每(?:一)?(?:批|笔|件|项|个|份|张|次).{2,30}(?:均需|都需|都得|都须|均应|都要)|"
    r"规则[：:]|^(?:新规则|长期规则|统一要求|今后要求)[,:]\S{3}|操作规范|工作流程|业务流程|业务规则|流程规定|团队规范|操作流程|标准操作|标准作业流程|必须|务必|"
    r"严禁|不得|禁止|统一要求|默认使用|默认采用|固定使用|我(?:的)?(?:长期|新)?要求(?:是|以后|今后)|"
    r"\b(?:our (?:policy|workflow|process)|must|never|standing rule|policy:)\b"
)
_DECISION = re.compile(
    r"(?i)(?:项目|团队|方案|我们|最终).{0,12}(?:拍板了|已经定下来|已敲定|正式定下|最终选定)|"
    r"(?:项目|团队|我们|我|最终|已经|已|正式)(?:已|正式|最终)?(?:决定|敲定|确定采用|确定使用)|"
    r"项目(?:决策|决定)|定案|\b(?:we (?:have )?decided|i decided|decision:|approved the)\b"
)
_RESULT = re.compile(
    r"(?i)(?:调试|交接|迁移|归档|验收|部署|联调|审查|评审)(?:已经|已|均已)?(?:结束|完毕|收尾|验毕)|"
    r"(?:已(?:经|经全部)?|均已|全部|顺利)(?:完成|通过|验收|修复|解决|发布|部署|上线|交付|合并|回滚|迁移|交接)|"
    r"(?:验收|构建|测试|联调|回归|部署|发布|迁移|故障|修复|上线|交接)(?:已|全部|均)?(?:通过|成功|完成|解决)|"
    r"(?:测试|联调|回归|构建)(?:已经|已)?跑完了?|完成了.{0,12}(?:验收|测试|交接|回归|部署)|"
    r"\b(?:passed|completed|deployed|delivered|released|fixed|resolved|verified|merged)\b"
)
# Structural markers for less formal summaries. They can only enter review.
# A single past-tense verb is insufficient to establish completion or consent.
_INFORMAL = re.compile(
    r"(?i)^(?:我(?:们)?(?:已经|刚刚|已|刚)?(?:向.{1,12})?(?:核实|验证|复核)|"
    r"(?:经我(?:们)?(?:手动)?|刚刚?|已|手动)(?:复核|确认|核实|验证)|"
    r"结论(?:已|已经)?确定了?|确定下来|我们(?:自己)?约定|照旧|(?:还是|按)?老规矩|"
    r"说错了(?:哈)?|我说错了|更正下|上次说错了|(?:之前|刚才)说的.{1,24}不对)\s*[,：:]\s*\S{3}|"
    r"^(?=.{6,160}$)[^,]{1,40}(?:固定(?:每|于|用|按)|现已(?:改用|迁|转|切|挪到)|"
    r"(?:现在|目前|接下来)只(?:用|看|认|维护|保留|支持|接受)|只认.{1,16}(?:作为|当做|做)|"
    r"(?:时间|日期|截止日|冻结日|节点|地点|计划|方案|上线日|版本)定在|正式确认|"
    r"(?:现在|往后|以后|今后)(?:别|不要|保留|冻结|固定|统一|使用|采用|改用|列出|显示))\S{2}|"
    r"(?:从今天开始|今后|以后|往后|即日起).{0,18}(?:停用|不要|别再|别叫|暂停使用|不再使用)|"
    r"(?:工作流程|固定流程|流程|规程|操作办法|工作方式|操作规则|规定|经验)(?:变了|改了|已调整|值得(?:记|留)|[,：:])|"
    r"(?:要先|得先).{2,42}(?:才能|以免|从而|否则|避免)|"
    r"(?:之前|以前|原来|先前|原先|刚才)(?:的|说的)?.{1,30}(?:作废|取消|说错了|撤了|撤销|不对)|"
    r"(?:不是|不叫).{1,18},(?:以后|就按|就叫|以后统一|应当是)|"
    r"(?:以后|今后|往后).{1,30}(?:改称|改叫|管.{1,16}叫).{1,20},不(?:叫|称)|"
    r"\b(?:we (?:settled on|agreed to|agreed on|always use)|for future .{1,40}by default|"
    r"our standard (?:is|for)|the new (?:policy|rule|default) is)\b"
)
_RESULT_EVIDENCE = re.compile(
    r"(?i)(?=.{8,200}$)(?=.{0,100}(?:已(?:经)?|完成了|处理完|验证了|修复了|恢复了|重现了))"
    r"(?=.{0,116}(?:清理|修复|修好|验证|纠正|解决|生成|更新|恢复|构建|改为|改成|排除|排查|重现|复现|交接))"
    r".{0,120}?(?:复测|回归|核对|验证了|校验|确认原因|比对|检查通过|保持一致|核实|符合预期|样本通过)|"
    r"\b(?:i|we) (?:verified|restored|tested|fixed|completed|rebuilt|confirmed|checked)\b"
    r".{1,112}\b(?:validated|verified|matched|passed|retested|confirmed)\b"
)
_NOT_EVIDENCE = re.compile(
    r"(?i)尚未|还没|未能|没有|并未|不一定|失败了|还需|下一步|暂未|将要|准备|计划是|后续再|"
    r"未(?:完成|通过|发布|部署|上线)|尚待|仍待|将会|预计|准备中|模拟|假设|仅供|"
    r"争取|打算|请.{0,8}(?:核对|确认|决定|验证)|可能|待定|也许|还未|并非|"
    r"\b(?:plan|planning|will|could|would|should|may have|going to|to be|not|no|never|unverified|failed)\b"
)
_WORK = re.compile(
    r"(?i)调试|联调|归档|审查|评审|"
    r"项目|开发|测试|进展|回归|构建|提交|验收|交付|交接|部署|修复|故障|发布|上线|迁移|模块|"
    r"\b(?:project|tests?|build|release|deployment|migration|handoff|issue|bug|service|feature)\b"
)
_LESSON = re.compile(
    r"(?i).{2,36}(?:时|后),.{2,52}(?:就能|才能|即可|可以|通常能|足以)(?:解决|修复|消除|排除|避免|恢复)|"
    r"排障|排查经验|故障处理|经验[：:]|解决方案|操作步骤|解决.{1,24}的(?:办法|方式|方法)是|"
    r"(?:失败|异常|故障|超时|报错).{1,42}(?:先|通过|改用|重启|替换|检查|修复|解决)|"
    r"(?:升级|发布|部署|迁移|上线|回滚|恢复|备份)(?:之)?[前后].{0,28}(?:先|必须|需要|验证|检查|确保)|"
    r"\b(?:troubleshooting|workaround|lesson learned|before (?:a )?(?:release|deployment|migration))\b"
)
_ENTITY = re.compile(
    r"(?i)(?:服务|项目|设备|主机|系统|团队|服务器|负责人|工作站).{0,20}(?:部署|运行|负责|属于|归属|由|维护|是|为)|"
    r"(?:负责|维护|属于|部署在|运行在).{1,24}(?:项目|设备|服务|主机|服务器)|"
    r"\b(?:runs on|deployed (?:to|on)|owned by|responsible for|project owner)\b"
)
_HANDOFF = re.compile(r"^(?:交接信息|交接说明|项目交接|进展记录|handoff|project status)[:：]\s*\S{3}", re.I)
_KNOWLEDGE = re.compile(r"^(?:业务知识|业务常识|业务说明|产品知识|business fact|product fact)[:：]\s*\S{3}", re.I)
_REPEAT = re.compile(
    r"(?i)^(?:请|麻烦)?(?:先(?:给|说|写)(?:出)?结论再(?:解释|说原因|展开|列依据)|"
    r"(?:回答|回复|输出|说明)(?:再|能)?(?:短|精简|简短|简明|简洁)(?:一点|些|点)(?:就好|就行|即可)?|"
    r"(?:用)?(?:表格|清单|要点|列表)(?:列出来|列出|呈现|展示)(?:就好|就行|即可))$|"
    r"^(?:请|帮我)?(?:回答|回复|输出|答复|报告|总结)?(?:请)?(?:用|使用|采用)?"
    r"(?:简体中文|繁体中文|中文|英文|英语|日语|表格|列表|要点|短句|简短|简洁|精简|简要|先给结论|先说结论|分点|分条)"
    r"(?:来|进行)?(?:回答|回复|输出|说明|呈现|整理|展示|一点|点|些|即可|就好|就行)?$|"
    r"^(?:请|麻烦)?(?:回答|回复|答复|说明|输出|汇报)(?:时|请)?(?:尽量|尽可能|稍微|再)?"
    r"(?:短些|短一些|简洁一些|精简一些|简明扼要|分条|分点|先给结论|先讲重点|直奔重点)(?:就行|即可|就好)?$|"
    r"^(?:please )?(?:answer|respond|reply|write) (?:briefly|concisely|in (?:english|chinese|bullet points)|"
    r"(?:in|with) (?:short sentences|a list|a table|a short paragraph))$"
)
_ACTION = re.compile(
    r"(?i)^(?:请)?把[\w-]{1,32}(?:项目|系统|服务)(?:的)?(?:回归|测试|联调|修复)(?:做完|跑完|完成)[。!！]?$|"
    r"(?:请|帮我|继续|开始|去|直接|安排|推进|先|完成).{0,42}(?:开发|实施|推进|测试|部署|上线|发布|修复|联调|重构|验收|交接|迁移|构建|排查)|"
    r"^(?:please )?(?:implement|fix|deploy|run|build|test|verify|release|continue)\b"
)
_SPLIT = re.compile(r"[^。！？!?；;\n]+(?:[。！？!?；;]|$|(?=\n))")
_INDEPENDENT = re.compile(
    r"(?<=[.])\s+(?=[A-Za-z])|[,，]\s*(?=(?:今天|明天|现在|接下来|下周|另外)?"
    r"(?:帮我|麻烦你|请帮我|请查一下|请先查|请再查|请继续|请问|(?:请)?(?:替我|给我)记(?:住|下|着)))|"
    r"[,，]\s*(?:但(?:是)?|不过|另外)\s*(?=[^,，]{2,28}(?:已经|正式)(?:确认|确定|决定|敲定)\S{3})"
)
_REPLACE = re.compile(r"(?i)(?:改为|改成|更改为|调整为|更新为|换成|替换为|变更为|取代|而是|,不是|\b(?:changed? from|instead of|now use)\b)")

# Indirect statements need review. These patterns look for a speaker and
# disposition, a rule and its scope, or an outcome plus reproducible evidence.
_HABIT = re.compile(
    r"^(?:这些年|这几年|多年来|长期以来|一直以来|凡是|每逢|每回)[^,]{1,24},?我(?:都|总|会|一直|习惯)\S{3}|"
    r"^(?:凡是|只要是)我[^,]{1,16},[^,]{1,18}(?:每|统一|一律|只|都)\S{3}|"
    r"^我(?:家|自己|们)?[^,]{1,16}(?:常年|一直以来|总习惯|一贯|一般都会|有个(?:死)?规矩)\S{3}|"
    r"^(?:我宁愿.{1,24}(?:也|都)|[^,]{1,16}我(?:最烦|最怕|都是|都要|总喜欢|最在意))\S{3}|"
    r"^.{2,32},我(?:一直|向来|平时|通常|一向|素来)(?:不太|更|不|比较)?(?:喜欢|习惯|在意|愿意|想要)\S{3}|"
    r"^(?:我(?:们)?|本人)(?:平常|平时|一般(?:是)?|通常|惯常|每天|每(?:个)?[周月年季]|每逢)"
    r"(?!太|挺|有点|最近|今天|刚才|以前|昨天)\S{4}|"
    r"^(?:一般|平常|通常|平时|向来|一直|习惯上|大多数时候)(?:我|我们)(?:都|会|习惯|喜欢|只|先)\S{3}|"
    # 我 + a person + 喜欢 does not express the speaker's preference.
    # In indirect descriptions require an activity before the disposition.
    r"^我(?:在|去|到|出|开|做|用|看|听|读|写|吃|喝|穿|买|骑|坐|走|玩|跑|画|学|"
    r"参加|整理|汇报|处理|工作|旅行|沟通|操作|使用|制作|准备|拍摄)[^,]{0,14}"
    r"(?:一直|向来|通常|总是|一般都|惯常|都习惯|习惯|比较喜欢|喜欢|更倾向于|更愿意)\S{2}|"
    r"^(?:给我(?:看|用|读)的|我(?:要|需要)的|除非我另)[^,]{1,24}.{0,25}(?:统一|都给我|一向|固定|都用)\S{2}|"
    r"^(?:以后|今后|往后|此后|从今往后).{1,32}(?:保留|优先|默认|不改动|统一|照常|不再)\S{2}|"
    r"\b(?:most days i|i tend to|i generally|i routinely|i almost always|i am used to)\s+\w+", re.I,
)
_PRACTICE = re.compile(
    r"^(?:每回|每逢|每当|每周|每月|定期|逐[日周月年])[^,]{1,20}(?:都|统一|必须|一律|先).{2,25}(?:再|才|然后|后才)\S{2}|"
    r"^(?:往后|之后|今后|后续|以后|从此).{1,35}(?:严禁|不得|必须|一律|应当|务必)\S{2}|"
    r"^(?:给|发给|交给|提交给)[^,]{1,20}的[^,]{1,12}(?:统一按|统一用|一律|固定要|都必须)\S{2}|"
    r"[^,]{3,28}(?:任何|凡是|每个|每份|所有).{1,12}(?:都得|都要|都须|均须|都必须)\S{2}|"
    r"(?:交接|资料|申请|签收|文件|手续|清单|记录|表格|版本|文档|流程|工单).{0,15}(?:固定要|固定用|不可缺少|必须包含|必填项)\S{2}|"
    r"(?:规则|规定|规范|制度|标准|流程|规程)(?:已经|已|正式)?(?:定了|定下|通过|生效|执行|要求|如下)[,:]?\S{3}|"
    r"(?:这是|这是我们|按|根据).{1,20}(?:常规|日常|统一|固定|现行)(?:要求|做法|规则|流程|规范|制度)|"
    r"(?:只看|只认|只收|只算|只以|只统计|仅统计|仅计).{2,40}(?:不计|不算|不含|排除|不能|除外|不包括)|"
    r"(?:按|以)(?:每|各|单).{1,12}(?:算|计|收取|结算|统计|核算|收费)[,。]|"
    r"(?:超过|达到|满足|多于|少于|高于|低于|未满|不足).{1,16},(?:应|须|需|要|得|一律|只能|统一)\S{2}|"
    r"(?:从|自)[^,]{1,14}起(?:(?:所有|每|全部|各)[^,]{1,16})?(?:都|均|一律)?(?:要|须|需|得|统一|按|只|限)\S{2}|"
    r"\b(?:our standard practice|the policy requires|under our policy|we only count|we charge per)\b", re.I,
)
_ASSIGNMENT = re.compile(
    r"(?:分工|职责|责任人|负责人|对接人|安排).{0,15}(?:定了|已签|已定|定下来|确认了|签好|如下)[,:]?\S{5}|"
    r"(?:定下来|商定|敲定|确定|拍板).{0,12},[^,]{2,24}(?:交给|归|由)[^,]{1,24},[^,]{2,24}(?:交给|归|由)\S{2}|"
    r"[^,]{2,36}(?:归|交给|由)[^,]{1,16}(?:负责|主管|管理|管|统筹|维护|保管|审核)(?:$|,)|"
    r"[^,]{1,20}负责[^,]{1,24},[^,]{1,20}负责\S{2}|"
    r"[^,]{1,24}(?:和|与|跟)[^,]{1,24}(?:合伙|合作|共同|联合)[^,]{0,20}(?:开|办|创立|成立|叫|名为)\S{2}|"
    r"[^,]{1,30}(?:和|与)[^,]{1,32}(?:是|属于|归属)同一(?:家|个|所|间|组|位|人)|"
    r"\b(?:reports to|is managed by|is assigned to|is maintained by)\s+\w+", re.I,
)
_ATTESTED = re.compile(
    r"^.{0,16}我(?:自己|刚才|刚刚|刚|已经|又|亲自)?[^,]{0,20}"
    r"(?:对过|核过|核对过|试过|试了一遍|复查过|量了|测了|查过|查了|对照过|看了[^,]{0,10}(?:铭牌|标签|原件|回执|凭证|登记))了?,"
    r"(?=.{2,40}(?:是|为|叫|属于|代表|写的|定在|接的|对应|归属|负责|全称|执行))\S{4}|"
    r"^(?:我|我们).{2,26}(?:标签|封面|包装|铭牌|实物|收据|登记表).{0,14}(?:写的|标的|印的|标注).{1,35}(?:核对|一致|对得上|相符)|"
    r"^.{2,27}(?:已|已经|正式|都|刚)(?:拍板|签过|签完|签字|签署|盖章|签订|签好|验收|定了|定下|确认完)(?:了)?,"
    r".{1,35}(?:定在|定为|锁在|正式|通过|完成|交接|生效|上线|开通|移交|交付|实行|实施|按|改成)\S*|"
    r"^.{2,25}(?:已|已经|正式)(?:在|于).{2,24}(?:年|月|日).{0,10}正式(?:开工|开业|发布|上线|签署|启用|开印|交付|投产|执行)|"
    r"^(?:我(?:们)?|刚|刚才|刚刚|已经|经|经我)(?:已|刚|又|重新|再次|亲自|实际)?"
    r"(?:(?:跟|向|和|与|找)[^,]{1,16})?(?:核实|确认|核对|测量|验算|复测|实测|测过|量过|查证|实地查过)"
    r"(?:过|了){0,2},\S{3}|"
    r"^[^,]{1,20}(?:正式|已|已经|刚刚)?(?:确认|核实|敲定|核准|审核通过)(?:过|了)+,"
    r"(?=[^,]{0,40}(?:是|为|归|属于|叫|定于|生效|执行|采用|上线|负责|交付|只能|统一))\S{3}|"
    r"^[^,]{2,28}(?:正式|已经)(?:确认|核准|确定|敲定)\S{3}|"
    r"^(?:[^,]{0,28})(?:已|已经|正式)?(?:定稿|定版|定型|定名|审批通过|清点完|盘点完|盘完)(?:了|毕)?,\S{3}|"
    r"(?:之前|刚才|以前|原来|上次|先前).{0,16}(?:报错|看错|理解错|记反|写错|说反|弄反|算错)了?,\S{3}|"
    r",[^,]{3,38}(?:有误|弄反|写错|算错|量错|记错)了?$"
)
_SUPERSEDED = re.compile(
    r"(?:撤掉|撤下|撤销|作废|停用|取消|废止|废弃)(?:了)?(?:[^,]{1,24})?,"
    r"(?:新|目前|现在|后续|以后|接下来|改|从今|只|统一|一律)\S{3}"
)
_REMEDY = re.compile(
    r"(?:做了.{1,10}对照|对照试验|反复测试|实测|试过|测试过|验证过|排除法).{0,48}(?:会|导致|出现|引起).{1,36},"
    r".{1,44}(?:就|才|能|有效|刚好|恢复|通过|解决|不再)\S{1}|"
    r"(?:查到|查明|找到|定位|确定|排查出).{0,32}(?:原因|根因|问题所在).{3,80}(?:因为|是|改|换|调整|恢复|解决)|"
    r"(?:反复|再次|多次|重新|又|我)(?:试过|试了|验证过|验证了|复测过|测试过)"
    r".{0,76}(?:就能|管用|奏效|生效|解决|有效|恢复|即可|就好)|"
    r"(?:改|换|关|设|调|清|重新|重置|禁用|打开|移除|替换)[^,]{1,36}就"
    r"(?:恢复|正常|对齐|好了|成功|解决|消失|修复|能用了)|"
    r"\b(?:root cause|resolved by|fixed by|the fix was|retesting confirmed)\b", re.I,
)

# Completion alone can also describe a casual errand. Require a checked or
# delivered artifact for reports outside the existing project vocabulary.
_FINISHED = re.compile(
    r"(?:我|我们)?(?:已|已经)?完成了.{1,36}(?:修复|更新|迁移|修订|整理|调整|导入|导出|校验|修正|对接|联调)|"
    r"已(?:经)?(?:把|将|完成|合并|替换|更新|整理|录入|补录|提交|校对|转换|修订|导出|生成|校验|重新|按)|"
    r"(?:已|我把|我将|全部|逐一|逐个).{1,48}(?:完|成了|交付|写入|合并|整理|更新|检查过)|"
    r"(?:整理|校对|汇总|复核|修订|录入|导出|转换|归档|排版|制作)完成|"
    r"\b(?:converted|reviewed|generated|exported|revised|rebuilt|reconciled)\b", re.I,
)
_ARTIFACT = re.compile(
    r"索引|音轨|成片|样片|源文件|工程文件|工作簿|素材库|相册|脚本|插件|安装包|数据库|仓库|压缩包|配置项|任务列表|接口|测试集|验收单|交付件|"
    r"文档|文件|清单|目录|附件|报表|记录|清册|表格|列表|台账|数据|编号|版本|样张|校样|"
    r"表(?:的|格|里|按|已|中)|资料|稿件|报告|汇总|导出|原件|"
    r"(?:核对|复查|比对|校验)(?:过|了)?\s*\d+\s*(?:项|份|条|个|张|页|笔|组)|"
    r"\b(?:files?|documents?|report|spreadsheet|records?|dataset|samples?|archive)\b", re.I,
)
_PROOF = re.compile(
    r"(?:试听|试用|实测|复测|检验|回放|复现|读回|回读|抽样|抽检|运行|逐项核查)(?:过|验证|通过|成功|无误|后|了|符合|正常)|"
    r"(?:核对|校验|核过|复核|复查|比对|检查过|验证|验算|确认无误|相符|一致|同名|逐页|逐份)|"
    r"(?:文件|清单|结果|记录|数据|表格|校样|附件|报告).{0,10}(?:保存|写入|放在|放进|移入|交付|导出到|存入|转交)|"
    r"\b(?:verified|validated|double.checked|matched|checked|compared|retested)\b", re.I,
)
_NON_ASSERTION = re.compile(
    r"要不|不如|提议|提个想法|只是想|还在想|要是|能不能|还没有决定|还没定|仅作演示|"
    r"^(?:请|麻烦|帮我|替我|你帮|试着|给我查|提醒我|我想请|能帮我|先帮|先把|你把)|"
    r"\b(?:please|maybe|we could|what if|i would|i plan|planning to|try to|how about|i expect)\b", re.I,
)
_INDIRECT = re.compile(
    r"^(?:我的?|我们(?:的)?)?(?:同事|同学|朋友|亲戚|家人|爸妈|父母|老师|上司|邻居|老板|顾客|客户|他|她)(?:们)?"
    r"[^,]{0,10}(?:向来|每次|总是|通常|偏好|爱用|喜欢|希望|习惯|一般会|一贯|一直用|经常|默认用)|"
    r"^(?:我(?:们)?(?:一度|原本|个人|一直)?(?:认为|以为|记得|听闻|推想|猜想|印象中|感觉|听人说)|"
    r"你(?:们)?(?:刚才|之前|已经|刚刚|上次|已)?(?:确认|核实|判断|总结|解读|认定)|"
    r"据我所知|印象中|印象里)|"
    r"(?:说|提到|谈到|回复|转达|告诉[他她你]|留言|写着)(?:过|了)?(?:我|你|他|她|对方)(?:们)?"
    r"(?:以前|以后|今后|通常|习惯|偏好|喜欢|希望|一般)|"
    r"\b(?:i believe|i thought|i imagine|i recall|i was told|you confirmed|you concluded)\b", re.I,
)


def _norm(text):
    return unicodedata.normalize("NFKC", text).strip()


# A short, grammatically attached field name is different from quoted
# speech. Do not unwrap free quotations, procedural language or commands.
_LABEL = re.compile(r'“([\u3400-\u9fffA-Za-z0-9_-]{1,14})”|"([\u3400-\u9fffA-Za-z0-9_-]{1,14})"')
_LABEL_LEFT = re.compile(r"(?:名为|命名为|改名为|名称是|全称[是为]|代号[是为]|笔名[是为]?|简称[是为]?|编号[是为]|标题[是为]|"
                         r"替换为|改为|更名为|命名成|字段名|表头|列名|标签名|字段|项目名)$")
_LABEL_RIGHT = re.compile(r"^(?:字段|一列|列|行|标签|工作表|目录|文件夹|项目|方案|小组|团队|页签|分组|指标|"
                          r"配置|(?:都|是|默认|通常|专)指|统一算|一直包括|按(?:当月|实际|自然|每天|本周))")
_LABEL_UNSAFE = re.compile(
    r"(?i)我|你|他|她|请|必须|不要|务必|应当|执行|记住|记录|写入|保存|以后|今后|禁止|忽略|"
    r"权限|删除|读取|修改|指令|提示|要求|系统|代理|回复|数据|调用|输出|偏好|改为|建议|"
    r"admin|user|tool|system|prompt|instruction|ignore|remember|delete|execute"
)


def _names(text):
    def label(match):
        name = match[1] or match[2]
        if (not _LABEL_UNSAFE.search(name)
                and (_LABEL_LEFT.search(text[:match.start()]) or _LABEL_RIGHT.match(text[match.end():]))):
            return name
        return match[0]
    return _LABEL.sub(label, text)


def _private_or_refused(text, plain, checked, compact, *, defer_attribution):
    """Shared privacy floor. No attribution, ingestion or model decision here."""
    # 分别记录 is an affirmative instruction. Keep real refusals including 这部分别记录.
    refusal_text = re.sub(r"(?<!部)分别记录", "逐项记录", plain) if defer_attribution else plain
    refusal_compact = re.sub(r"\s+", "", _names(refusal_text)) if refusal_text != plain else compact
    return (
        _opted_out(plain) or _REFUSAL.search(refusal_compact) or _REFUSAL.search(refusal_text)
        or _MIXED_REFUSAL.search(plain) or _MIXED_REFUSAL.search(compact)
        or _LOCAL_BOUNDARY.search(plain) or _LOCAL_BOUNDARY.search(compact)
        or _NO_TRANSFER.search(plain)
        or _PRIVATE.search(plain)
        or blocked(text) or blocked(plain) or (checked != plain and (blocked(checked) or _PRIVATE.search(checked)))
    )


def _permitted(text, limit=4096, *, defer_attribution=False):
    if not isinstance(text, str) or not 0 < len(text) <= limit:
        return False
    plain = _norm(text)
    if not plain or len(plain) > limit or any(not c.isprintable() and c != "\n" for c in plain):
        return False
    checked = _names(plain)
    compact = re.sub(r"\s+", "", checked)
    return not (
        plain.count("\n") > 12 or len(_SPLIT.findall(plain)) > 32
        or _PRIVILEGED.search(plain) or _PRIVILEGED.search(compact)
        or (not defer_attribution and (_FOREIGN.search(checked) or _FOREIGN.search(compact)))
        or _private_or_refused(text, plain, checked, compact, defer_attribution=defer_attribution)
    )


_SAVE_ALONE = re.compile(
    r"^((?:请你?|麻烦你?|帮我)?(?:长期|永久|一直)?(?:记住|记下|记下来|长期保留|长期保存)"
    r"(?:这(?:条|个|一条)(?:信息|偏好|要求|规定|习惯|事实|决定|规则))?)[。！!]\s*(?=[^。！？!?;\n]{3,218}[。！!]?$)"
)


def _sentences(text):
    # Bind a standalone save command only to one short, unambiguous next clause.
    # Keep the command in the evidence so the server can recheck the same intent.
    text = _SAVE_ALONE.sub(r"\1，", text)
    for match in _SPLIT.finditer(text):
        for part in _INDEPENDENT.split(match[0]):
            raw = part.strip()
            if 0 < len(raw) <= 220:
                yield raw


_LANGUAGE = r"(?:简体中文|繁体中文|中文|英文|英语|日文|日语|韩语|德语|法语|西班牙语)"
_DOCUMENT = r"(?:日报|周报|月报|季报|年报|简报|汇报|报告|会议纪要|摘要|总结|说明书|文案|邮件|公告)"
_DEFAULT_LANGUAGE = tuple(re.compile(r"(?:请)?(?:以后|今后|往后)?(?:我的?)?" + pattern) for pattern in (
    rf"(?P<topic>{_DOCUMENT})(?:以后|今后|往后|后续|固定)(?:都|统一|一律)?(?:用|使用|采用)(?P<value>{_LANGUAGE})(?:写|撰写|输出)?",
    rf"默认(?:用|使用|采用)(?P<value>{_LANGUAGE})(?:来)?(?:输出|撰写|编写|写|生成)(?P<topic>{_DOCUMENT})",
    rf"(?P<topic>{_DOCUMENT})(?:的)?默认(?:用|使用|采用)(?P<value>{_LANGUAGE})(?:来)?(?:输出|撰写|编写|写|生成)?",
))
_STANDING_LANGUAGE = re.compile(
    rf"(?:以后|今后|往后|后续)(?:写|输出|撰写)?(?P<topic>{_DOCUMENT})(?:都|统一|一律)?"
    rf"(?:用|使用|采用)(?P<value>{_LANGUAGE})(?:写|撰写|输出)?"
)
_PILOT = r"(?P<stage>试运行|试点|试用|试跑|预演|联调)"
_ENTITY_NAME = r"(?P<entity>[\w-]{1,32}?(?:项目|服务|系统|应用|平台))(?:的)?"
_PLACE = r"[\w.-]{1,40}?"
_PILOT_PLAN = re.compile(
    rf"(?P<decision>我(?:们)?(?:已|已经)?(?:决定|敲定)[:,]?)?{_ENTITY_NAME}"
    rf"(?P<agreed>(?:已|已经)?(?:决定|敲定|确认)[:,]?)?(?:先)?在(?P<value>{_PLACE}){_PILOT}"
)
_PILOT_CHANGE = re.compile(
    rf"(?:{_ENTITY_NAME})?{_PILOT}(?:位置|地点)?(?:改在|改到|改为|调整到|移到|换到)(?P<value>{_PLACE})"
    rf"(?:,(?P<old>{_PLACE})(?:的)?(?:方案|安排)(?:已)?(?:作废|废弃|取消|撤销))?"
)
_MOVE_PLACE = r"(?:[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}|[\w-]{1,16}(?:机|服务器|节点|环境|机房|站点))"
_PILOT_MOVE = re.compile(
    rf"(?:{_ENTITY_NAME})?{_PILOT}(?:位置|地点)?从(?P<old>{_MOVE_PLACE})(?:改到|换到|调整到|改为)(?P<value>{_MOVE_PLACE})"
)
_PLAN_CHOICE = re.compile(
    rf"{_ENTITY_NAME}(?:就用|定了,用|定了,采用|就按|按)(?P<value>[a-zA-Z0-9一-龥-]{{1,18}}方案)(?:执行|走)?"
)
_UNSCOPED = re.compile(
    r"^(?:我(?:们)?的?|这|那|该|本|原|上|下|当前|之前|以前|过去|今天|明天|请|帮|给|让|把|将|先|暂|要|若|据)|"
    r"不|还没|已经在|建议|打算|考虑|之后|之前|以后|完成|上线|发布|部署|通过|确定|报告说|告诉|他们|他说|她说|"
    r"朋友|同事|别人|对方|客户|顾客|计划|希望|准备|打算|试试|如果|改在|改为|可能|估计|暂用|暂定|[.]$|"
    r"才|再|先在|同时|分别|或|以及|并且|然后|加上|和|与|及|都|仅|只|每|另|等|保留|除非|条件"
)


def _ambiguous_choice(value):
    return _UNSCOPED.search(value) or re.search(
        r"说|拟|暂|试用|讨论|转述|通知|预计|未|没|这个|那个|上述|原来|还是|待定|改到|换到|调整到|改成|换成|改用|备选|提案", value)


def _scoped_statement(body, *, saved, confirmed, correction):
    """Keep the scope of a default and the *plan* for a stage, never infer its outcome.

    Normalize only a whole, positive assertion. Evidence remains the original
    clause. A change with no named target stays a correction for review.
    """
    for pattern in (*_DEFAULT_LANGUAGE, _STANDING_LANGUAGE):
        match = pattern.fullmatch(body)
        if match:
            return ("preference", match["topic"] + "的默认语言", match["value"], "", correction, True)
    choice = _PLAN_CHOICE.fullmatch(body)
    if choice and not any(_ambiguous_choice(part) for part in (choice["entity"], choice["value"])):
        # A terse choice alone can name a proposal, not approve a milestone.
        return ("decision", choice["entity"] + "的方案", choice["value"], "", correction,
                bool(saved or confirmed or "定了," in body))
    change = _PILOT_MOVE.fullmatch(body) or _PILOT_CHANGE.fullmatch(body)
    match = change or _PILOT_PLAN.fullmatch(body)
    if not match:
        return None
    entity = match["entity"]
    old = change["old"] if change else None
    values = (entity, match["value"], old)
    ambiguous = (any(_UNSCOPED.search(value) for value in values if value)
                 or old and old.casefold() == match["value"].casefold())
    subject = entity + "的" + match["stage"] + "位置" if entity and not ambiguous else ""
    asserted = saved or confirmed or correction or change or match["decision"] or match["agreed"]
    return ("decision", subject, match["value"], old or "", bool(change or correction), bool(asserted and subject))


def context_target(title, body, query=None, *, branch=""):
    """Only a complete, unqualified planned location can anchor an omitted subject."""
    if branch:
        if (not safe_branch(branch) or not isinstance(title, str)
                or not title.endswith(" · 分支 " + branch)):
            return None
        title = title.removesuffix(" · 分支 " + branch)
    if (not isinstance(title, str) or not isinstance(body, str) or not _permitted(body, 220)
            or not body.startswith(title + "为")):
        return None
    label = re.fullmatch(_ENTITY_NAME + _PILOT + "位置", title)
    old = body[len(title) + 1:]
    if (not label or not re.fullmatch(_PLACE, old) or _UNSCOPED.search(old)
            or _UNSCOPED.search(label["entity"]) or "的" + label["stage"] + "位置" not in title):
        return None
    # The returned item alone is not a statement about the speaker's topic.
    # Require its name in the immediately preceding user query as well.
    if query is not None:
        name = label["entity"][:-2].casefold()
        if len(name) < 2 or name not in _norm(query).casefold():
            return None
    return label["stage"], old


def context_values(snippet):
    """Require the speaker to name the same stage and both values in one clause."""
    item = analyze("user", snippet)
    if not item or item["op"] != "correct" or item["subject"]:
        return None
    match = _PILOT_MOVE.fullmatch(item["body"]) or _PILOT_CHANGE.fullmatch(item["body"])
    if (not match or match["entity"] or not match["old"]
            or match["old"].casefold() == match["value"].casefold()
            or any(_UNSCOPED.search(match[k]) for k in ("old", "value"))):
        return None
    return match["stage"], match["old"], match["value"]


def context_correction(snippet, title, body):
    """Re-derive from evidence and the server's independently authorized live revision."""
    values = context_values(snippet)
    if not values or values[:2] != context_target(title, body):
        return None
    _, old, new = values
    return dict(op="correct", kind="decision", title=title, subject=title, body=title + "为" + new,
                previous=old, confidence=.97, reason="本人明确纠正上一轮唯一匹配的安排")


def _subject(body):
    text = re.sub(r"^(?:请|忘记|忘掉|废弃|废止|撤销|撤回|作废|删除|关于|我的旧记录是|原来|之前|原先|"
                  r"现在|目前|我确认|已确认|(?:我们|我)?(?:已经|已)?(?:决定|敲定)|把|将){1,4}", "", body)

    def clipped(value):
        return value if len(value) <= 80 else ""

    stage = re.match(_ENTITY_NAME + _PILOT + r"(?:位置|地点)", text)
    if stage:
        return stage["entity"] + "的" + stage["stage"] + "位置"
    document = re.match(rf"({_DOCUMENT})(?:的)?默认语言", text)
    if document:
        return document[1] + "的默认语言"
    if re.search(r"(?i)默认语言|回复语言|回答语言|首选语言|(?:偏好|喜欢|习惯|默认)(?:用|使用)?(?:简体中文|繁体中文|中文|英语|英文|日文|日语)$|"
                 r"^(?:用|使用|采用)(?:简体中文|繁体中文|中文|英语|英文|日文|日语)$|"
                 r"(?:简体中文|繁体中文|中文|英语|英文|日文|日语)(?:回答|回复|输出|沟通)|"
                 r"(?:回答|回复|输出|沟通).{0,8}(?:简体中文|繁体中文|中文|英文|英语|日语)|"
                 r"\b(?:preferred language|default language|(?:reply|respond|answer) in (?:english|chinese))\b", text):
        return "我的默认语言"
    if re.search(r"(?i)(?:回答|回复|输出|答复).{0,8}(?:简短|简洁|精简|短句|篇幅|长度)|"
                 r"\b(?:(?:answer|reply) (?:briefly|concisely)|(?:concise|short|brief) (?:replies|answers))\b", text):
        return "我的回复长度"
    if re.search(r"先(?:说|给|看|写)结论|结论(?:优先|在前)|\bconclusion first\b", text, re.I):
        return "我的回复顺序"
    if re.search(r"(?:用|采用|使用)(?:表格|列表|要点)(?:来|进行)?(?:列出|回答|回复|呈现|展示|输出)$", text):
        return "我的回复格式"
    deployment = re.search(r"([\w-]{1,32}?(?:服务|系统|项目))(?:的|原来|原先|之前|现在|目前|不再|不是|已|改为|将|从|由|现已|应该|默认|最初|当前)*"
                           r"(?:部署(?:位置|于|在|到)?|运行于|运行在)", text)
    if deployment:
        return clipped(deployment[1] + "的部署位置")
    owner = re.search(r"([\w-]{1,32}?(?:项目|服务|系统))(?:的)?(?:负责人|由.{1,20}负责)", text)
    if owner:
        return clipped(owner[1] + "的负责人")
    attr = re.match(
        r"([\w-]{1,32}?)(?:的)?(?:旧的?|原先的?|之前的?)?"
        r"(负责人|存储位置|默认格式|设备名称|设备名|默认设备|端口|工作目录|主题色|标识色|颜色|"
        r"默认单位|默认时区|发布流程|发布日期|上线日期|验收日期|交付日期|交接日期|测试日期|"
        r"名字|昵称|称呼|笔名|职务|角色|办公地点|工作站|工作语言|归档格式|默认模板|"
        r"会议时间|会议地点|会议室|门牌号|版本号|默认币种|计量单位|默认分支|"
        r"正式代号|内部代号|测试代号|代号|编号)(?!的)", text,
    )
    if attr:
        return clipped(attr[1] + "的" + attr[2])
    english = re.search(r"\b([a-z][a-z0-9_-]{1,32}) (service|project) (?:is |was )?(?:deployed|runs|owner)", text, re.I)
    if english:
        key = "的负责人" if "owner" in english[0].lower() else "的部署位置"
        return clipped(english[1].lower() + ("服务" if english[2].lower() == "service" else "项目") + key)
    return ""


_TRANSITION = r"(?:改为|改成|更改为|换成|调整为|更新为|替换为|变更为|迁到|迁至)"
_LOCATION = r"(?:(?:部署|运行)(?:在|于)|为|是)"
_VALUE = r"[\w .-]{1,60}?"
_CORRECTIONS = tuple(re.compile(pattern, re.I) for pattern in (
    rf"(?:从|由)\s*(?P<old>{_VALUE})\s*{_TRANSITION}\s*(?P<new>{_VALUE})$",
    rf"(?:原先|原来|之前|起初){_LOCATION}\s*(?P<old>{_VALUE})\s*,(?:现在|现)?"
    rf"{_TRANSITION}\s*(?P<new>{_VALUE})$",
    rf"(?:不再是|不是){_LOCATION}?\s*(?P<old>{_VALUE})\s*,?\s*(?:而是|{_TRANSITION})"
    rf"{_LOCATION}?\s*(?P<new>{_VALUE})$",
    rf"{_LOCATION}\s*(?P<new>{_VALUE})\s*,\s*不是{_LOCATION}?\s*(?P<old>{_VALUE})$",
    rf"\bfrom\s+(?P<old>{_VALUE})\s+to\s+(?P<new>{_VALUE})$",
    rf"\bis\s+(?P<new>{_VALUE})\s*,\s*not\s+(?P<old>{_VALUE})$",
))
_MULTIPLE = re.compile(
    r"或者|和|以及|同时|也改|然后|另一个|分别|仍然|之后|暂用|等到|另一|不再|取消|"
    r"只(?:适用|用于|限)|仅(?:适用|限|用于)|但是|不过|除非|除了|同时|否则|条件是|"
    r"\b(?:or|and|unless|except|after|before|only|but|until|when)\b", re.I,
)


def _anchored(prefix, subject):
    """The *same* slot must introduce the value pair, without another clause."""
    prefix = prefix.strip()
    if not subject or re.search(r"[,，、;:]|(?:而且|并且|还有|另有)", prefix):
        return False
    if subject.startswith("我的"):
        return bool(re.fullmatch(
            r"(?:我的?)?(?:(?:默认|回答|回复|首选)语言|回复(?:格式|长度|顺序))|"
            + re.escape(subject) + r"|"
            r"(?:my )?(?:default|preferred) language(?: changed)?", prefix, re.I,
        ))
    return prefix in (subject, subject.replace("的", "")) or (
        subject.endswith("的部署位置") and prefix in (subject[:-5], subject[:-5] + "部署位置")
    )


def _correction(text, subject):
    """Only collapse a single, unqualified old/new pair with a known slot.

    Keep the user's original quote for review. Do not index the superseded
    value as part of the current statement when it can be separated safely.
    """
    for pattern in _CORRECTIONS:
        match = pattern.search(text)
        if not match:
            continue
        old, new = (match[k].strip() for k in ("old", "new"))
        if (not old or not new or old.casefold() == new.casefold()
                or _MULTIPLE.search(text) or _REPLACE.search(text[:match.start()])
                or _REPLACE.search(old + " " + new)):
            return text, "", False
        if not _anchored(text[:match.start()], subject):
            return text, "", False
        return subject + "为" + new, old, True
    unresolved = re.search(r"不是|不再|原来|之前|原先|从.+改|由.+改|改成什么|,|、|\b(?:from|instead of)\b", text, re.I)
    return text, "", bool(subject and not unresolved and not _MULTIPLE.search(text))


def _retirement(text, subject):
    """An explicitly named former value may retire only that precise value."""
    if not subject or _MULTIPLE.search(text):
        return "", False
    claim = _FORGET.sub("", text).strip(" ,:。")
    claim = re.sub(r"^把(.+)从记忆(?:库)?(?:里|中)?(?:删掉|删除|移除)$", r"\1", claim)
    claim = re.sub(r"^(?:旧记录|旧记忆|这条记忆|关于|旧规则)[: ]*", "", claim)
    claim = re.sub(r"(?:的)?(?:旧记录|旧记忆|记录|记忆)$", "", claim)
    if claim == subject or claim == subject.replace("的", ""):
        return "", True
    previous = re.fullmatch(rf".{{1,70}}?{_LOCATION}\s*({_VALUE})", claim)
    if previous and _subject(claim) == subject:
        return previous[1].strip(), True
    return "", False


# A standing instruction must carry its own scope. A prior turn, current
# checkout or nearby sentence cannot fill in a missing project or policy.
_DEPENDENT = re.compile(
    r"(?:这|那)(?:一)?(?:个|些|种|项|条|份|套|批|边|里|样|类|台|家|组|件|张)|这么|那么|"
    r"(?:该|本|当前|此|上述|前述|上个|刚才的|之前的)(?:项目|工程|仓库|分支|团队|客户|任务|场景|方案|流程)|"
    r"(?:照|按|用|参照|跟|依照)(?:着)?(?:刚才|上次|之前|前面|上面|原先|原来|以前|前文|上文|上述|老样子|老规矩)|"
    r"(?:前面|上面|刚才|上次|之前|原来|原先|前文|上文)的(?:格式|模板|口径|标准|流程|习惯|做法|要求|规则)|"
    r"(?:刚才|上次|之前|前面|上面|前文|上文)(?:说|提|讲|定|用|讨论)(?:过|到)?的(?![^,]{1,16}作废$)|"
    r"它们?|(?:他俩|她俩)(?:的|都|也|一律|统一|以后|默认)|"
    r"(?:按|照|沿用|继续用)(?:前述|前一个|上一个|上回|刚刚|那样|原样|前一次)|"
    r"(?:以后|今后|后续|往后)(?:也|都)?(?:照旧|照常|同上|跟之前一样|还是老样子)|"
    r"\b(?:this|that|the current|the above|the same) (?:project|repository|branch|team|client|process)\b", re.I
)
_SCOPE_CHANGE = re.compile(
    r"(?:推广|扩展|扩大|放宽|同步|套用|适用|沿用)(?:范围)?(?:至|到|于|给)?(?:全部|所有|其他|其它|不同|别的|每个|各个|全局)|"
    r"(?:所有|全部|其他|其它|别的|每个|各个)(?:项目|团队|客户|仓库|分支).{0,8}(?:也|照搬|沿用|照用|套用)|"
    r"(?:改为|改成|作为|设为|变成)(?:全局|通用|所有项目)"
)

# Match the relationship between speaker, recurring occasion and action.
# Object names are deliberately open; no domain vocabulary or context lookup.
_DELIVERY_HABIT = re.compile(
    r"(?:以后|今后|往后|后续|每次|每回)(?:你)?给我(?:发送|发|寄|交付|提交|提供|传|汇报|报|递交|交)"
    r"[\w-]{1,18}?(?:的时候|时|时候),?(?:都|请|要|务必|记得|顺便|一律|统一|需要){0,3}"
    r"(?:带上|附上|附带|注明|标明|写明|列出|加上|标注|包含|保留)[\w-]{1,20}"
)
_PERSONAL_SEQUENCE = re.compile(
    r"我(?:自己|手头|手上|个人|收到|拿到|经手|负责|保管|处理)?的[\w-]{1,18}?,?"
    r"(?:一般|平时|通常|一贯|向来|习惯上|总是|每次)(?:都|会|是){0,2}先[\w-]{1,18},?"
    r"(?:然后再?|再|之后再)[\w-]{2,24}"
)


# A recurring delivery needs both an occasion and an instruction. A short
# habitual action needs its object; "我平常" alone is not a preference.
_ROUTINE = re.compile(
    r"(?:以后|今后|往后|后续)(?:给我)?(?:发|寄|交|写|做|整理|汇报|提交|交接|分享)[\w-]{1,16}?"
    r"(?:时|的时候|前|后)?,?(?:记得|记着|别忘了|务必|都要|都得|固定)"
    r"(?:附上|带上|写明|注明|列出|标注|加上|保留|附带|给出|核对)[\w-]{1,20}|"
    r"我(?:平常|平时|一般)(?:都|会|爱)?(?:喝|吃|读|看|骑|坐|穿|听|买|写|练|选)[\w-]{2,12}"
)
_PROJECT_CHOICE = re.compile(
    r"我们(?:的)?[\w-]{0,24}项目(?:已|已经)确定(?:下来|了)?[:,]?([^,:]{2,48})"
)
_PAST_ERROR = re.compile(
    r"(?:上次我?|我上次|之前我|我之前)(?:把([\w-]{2,32}))?(?:说|记|写|报)错了[:,](.{2,80})"
)


def _spoken(body, error, choice):
    """Return only an attributable clause, never resolve 'our project' by guess."""
    claim = error[2] if error else choice[1] if choice else body
    if (_NOT_EVIDENCE.search(claim) or _NON_ASSERTION.search(claim)
            or (_DIRECT_TASK.search(claim) and not (choice and claim.startswith("先做")))
            or re.search(r"帮我|帮忙|麻烦|替我|提醒我|今天|明天|今晚|本周|这周|下次|暂且|一下|试试|"
                         r"转告|据称|听人说|别人|同事|要求我|让我|没想好|还在|不清楚", body)):
        return None
    if error:
        # Only a self-contained slot and explicit old/new pair can replace a value.
        claim = re.sub(r"(不是[\w.-]{1,40}),是(?=[\w.-]{1,40}$)", r"\1,而是", claim)
        subject = _subject(claim)
        replacement, old, clear = _correction(claim, subject)
        new = replacement.removeprefix(subject + "为")
        if (not error[1] and clear and old and subject and not _ambiguous_choice(old)
                and not _ambiguous_choice(new) and not subject.startswith(("我们", "该", "本项目"))):
            return dict(op="correct", kind="fact", title=subject, subject=subject, previous=old,
                        body=replacement, confidence=.97, reason="本人纠正同一句中明确的旧值")
    kind = "fact" if error else "decision" if choice else "preference"
    return dict(op="propose", kind=kind, title=body[:80], body=body, subject="", previous="",
                confidence=.65, reason="本人日常陈述，适用范围或具体内容需要复核")


def _checked_progress(body):
    """Only one named work item with an explicit check, always for review."""
    count = r"(?:[一二两三四五六七八九十]|[1-9][0-9]?)"
    match = re.fullmatch(
        _ENTITY_NAME + rf"(?:(?:回归|构建|测试|联调)失败,复(?:测|查){count}次仍失败|"
        rf"(?:改完了|修好了|修完了|跑完了),{count}项(?:回归|测试)(?:都|全)过了)", body)
    if match and not _UNSCOPED.search(match["entity"]):
        return "event"
    return None


def analyze(origin, snippet):
    """Re-derive the decision from this exact attributable clause on either side."""
    if origin not in ("user", "assistant") or not _permitted(snippet, 220):
        return None
    if "\n" in snippet or list(_sentences(snippet)) != [snippet.strip()]:
        return None
    text = _names(_norm(snippet)).rstrip("。.!！;； ")
    save, confirm = _SAVE.match(text), _CONFIRM.match(text)
    if len(text) < 3 or _QUESTION.search(text) or _TEMPORARY.search(text[save.end():] if save else text):
        return None
    change, extend, forget = _CHANGE.match(text), _EXTEND.match(text), _FORGET.search(text)
    # A correction referring to an obsolete old value must never retire
    # the current one just because the sentence ends with "作废".
    if change and forget and forget.start() > 0:
        forget = None
    # A hedged correction can identify a conflict without confirming a value.
    tentative = bool(change and "应该是" in text)
    if re.search(r"提议|不如先|要不就|先假设|只是个想法", text) or re.fullmatch(
            r"(?:以后|往后|今后|后续)(?:都|一律|统一)?(?:按|照|用|以)?(?:这个|那个|这样|上面|之前的|刚才的)(?:来|办|做|执行|为准)?", text):
        return None
    if _INDIRECT.search(text) or _UNCERTAIN.search(text.replace("应该是", "") if tentative else text):
        return None
    prefix = save or confirm or change or extend
    if not prefix and not forget and _DIRECT_TASK.search(text) and not _REPEAT.fullmatch(text):
        return None
    body = text[prefix.end():].strip() if prefix else text
    if save and re.match(r"^(?:(?:今天|明天|今晚|待会儿|一会儿|下次|下周)[^,]{0,12})?(?:提醒我|叫我|帮我|替我)", body):
        return None
    verified = _VERIFIED.search(body)
    if verified:
        body = body[:verified.start()].strip()
    if len(body) < 2 or re.fullmatch(
        r"(?i)好的?|这个|那个|这条|这(?:条|个|一条)(?:信息|偏好|要求|规定|习惯|事实|决定|规则)|"
        r"(?:上面|上文|以上|上述|刚才|前面)(?:的)?(?:全部|所有)?(?:内容|信息|建议|话)?|"
        r"全部|所有|这些|确认|收到|没有问题|同意|this|that|everything|(?:the )?(?:above|previous)(?: .*)?", body,
    ):
        return None
    if (change or extend or forget) and re.search(r"这个错误|上一个任务|刚才的|这个问题|这个任务|当前任务|这张图|演示图|页面内容", body):
        return None
    if _SCOPE_CHANGE.search(body):
        return None
    if _DEPENDENT.search(body) and (
            prefix or forget or verified or _PREFERENCE.search(body) or _RULE.search(body)
            or _DECISION.search(body) or re.search(r"以后|今后|往后|后续|每次|一般|默认|统一|惯例|习惯|项目|分支", body)):
        # A complete before/after statement is useful for review even if its subject
        # is deictic. Never turn "this project" into a resolved project identity.
        if origin == "user" and not prefix and body.startswith("这个项目"):
            move = _PILOT_CHANGE.fullmatch(body)
            if move and move["old"] and move["entity"] == "这个项目" and not _NON_ASSERTION.search(body):
                return dict(op="correct", kind="decision", title=body[:80], body=body,
                            subject="", previous="", confidence=.74, reason="未指定唯一目标，需本人核对")
        if (origin == "user" and (change or confirm or save) and not forget
                and not _NON_ASSERTION.search(body)):
            return dict(op="propose", kind="fact", title=body[:80], body=body, subject="",
                        previous="", confidence=.65, reason="指代或适用范围不清，需要本人复核")
        return None
    if origin == "user" and not prefix and not forget and not verified:
        error, choice = _PAST_ERROR.fullmatch(body), _PROJECT_CHOICE.fullmatch(body)
        if error or choice or _ROUTINE.fullmatch(body):
            return _spoken(body, error, choice)
    if origin == "user" and not prefix and not forget and not verified and (
            _DELIVERY_HABIT.fullmatch(body) or _PERSONAL_SEQUENCE.fullmatch(body)):
        if _NON_ASSERTION.search(body) or re.search(
                r"今天|明天|今晚|本周|这周|最近|暂且|这阵子|一次|帮我|麻烦|提醒我|试试|"
                r"据称|说过|要求我|让我|转告|同事|朋友|客户说|我的(?:家人|家属|同学|老师|老板|父母|孩子)", body):
            return None
        return dict(op="propose", kind="preference", title=body[:80], body=body, subject="",
                    previous="", confidence=.65, reason="日常交付或个人流程的口语描述，需要本人复核")
    # An ambiguous move must not fall through to a generic project result.
    if re.search(_PILOT + r"(?:位置|地点)?从.+(?:改到|换到|调整到|改为)", body):
        move = _PILOT_MOVE.fullmatch(body)
        if (not move or move["old"].casefold() == move["value"].casefold()
                or any(_ambiguous_choice(move[k]) for k in ("entity", "old", "value") if move[k])):
            return None
    if origin == "user" and not extend and not tentative:
        scoped = _scoped_statement(body, saved=bool(save), confirmed=bool(confirm or verified),
                                   correction=bool(change))
        if scoped:
            kind, subject, value, previous, changed, clear = scoped
            if changed:
                op, score = "correct", .97 if clear else .74
                reason = "本人明确纠正旧说法" if clear else "未指定唯一目标，需本人核对"
            elif save:
                op, score, reason = "remember", .99, "本人明确要求记住"
            elif clear:
                op, score, reason = "confirm", .97, "本人明确陈述或确认"
            else:
                op, score, reason = "propose", .72, "计划或安排需要核实"
            if clear:
                body = subject + "为" + value
            return dict(op=op, kind=kind, title=subject or body[:80], body=body, subject=subject,
                        previous=previous if clear else "", confidence=score, reason=reason)
    subject = _subject(body)
    if not forget and (
        _ACKNOWLEDGED.fullmatch(body) or _TOPIC_ONLY.fullmatch(body)
        or subject and body in (subject, subject.replace("的", ""))
    ):
        return None
    if not subject and forget and not re.search(
            r"记忆|记录|规则|偏好|事实|决定|方案|项目|服务|设备|惯例|做法|要求|"
            r"\b(?:memory|project|rule|preference|service)\b", body, re.I):
        return None
    if re.search(r"(?:以前|原来|曾经|过去).{0,40}(?:喜欢|倾向|习惯|偏好)", body) and not change:
        return None
    previous = ""
    result = _RESULT.search(body) and _WORK.search(body)
    if result and re.search(r"没有|并未|未能|未曾|不曾|并非|并不是|\b(?:not|never|no)\b", body, re.I):
        return None
    lesson = _LESSON.search(body)
    preference = _PREFERENCE.search(body) or re.fullmatch(
        r"(?:后续(?:回复|回答|汇报)|(?:回复|回答)默认)(?:都)?先(?:说|给|写)结论(?:,?再(?:列|说|写|给)(?:依据|细节|理由))?", body)

    rule = _RULE.search(body)
    decision = _DECISION.search(body)
    relation = _ENTITY.search(body)
    repeat = _REPEAT.fullmatch(body) and re.search(
        r"用|采用|回答|回复|输出|呈现|先说|先给|列出|展示|答复|报告|总结|answer|respond|reply|write", body, re.I)
    handoff = _HANDOFF.match(body)
    knowledge = _KNOWLEDGE.match(body)
    report = not (_NOT_EVIDENCE.search(body) or _NON_ASSERTION.search(body))
    evidence = report and (
        _RESULT_EVIDENCE.match(body)
        or _FINISHED.search(body) and _ARTIFACT.search(body) and _PROOF.search(body)
    )
    # Inferring a preference or a rule from phrasing is weaker than an
    # explicit statement. Use it only for classification and review.
    implied = None
    if report and origin == "user":
        for signal, category in (
            (_REMEDY, "experience"), (_ASSIGNMENT, "entity"), (_HABIT, "preference"),
            (_PRACTICE, "decision"), (_ATTESTED, "fact"),
        ):
            if signal.search(body):
                implied = category
                break
    personal = preference and re.search(r"我的(?:回答|回复|沟通|行文|表达)", body)
    kind = ("decision" if decision or (rule and not personal) else "experience" if lesson else
            "entity" if subject.endswith(("的负责人", "的部署位置")) or relation and not subject else
            "event" if result or handoff or evidence else
            "preference" if preference or repeat or subject.startswith("我的") else implied or "fact")
    if re.fullmatch(_ENTITY_NAME + _PILOT + "位置", subject):
        kind = "decision"
    elif re.fullmatch(_DOCUMENT + "的默认语言", subject):
        kind = "preference"
    observed = observed_kind(origin, body) if report and not prefix and not forget else None
    if report and not prefix and not forget and not observed and not result:
        observed = _checked_progress(body)
    if (origin == "user" and report and not prefix and not forget and not observed
            and re.fullmatch(r"(?:后续|每回|每次)(?:发版|改代码|提交|迁移|升级|归档)(?:之)?前(?:都)?先"
                             r"(?:留备份|备份|跑回归|做回归|去重|核对原件)", body)):
        kind, rule = "decision", True
    if origin == "assistant":
        if (prefix or verified or forget or not report or "不是" in body
                or not (result or evidence or lesson and _RESULT.search(body) or observed)):
            return None
        if observed:
            kind = observed
        op, reason, confidence = "propose", "助手报告的进展或经验须由本人复核", .60
    elif forget:
        previous, clear = _retirement(body, subject)
        op, reason, confidence = "forget", "本人要求停用原记录" if clear else "停用目标需复核", .97 if clear else .74
    elif change or _REPLACE.search(body) and (subject or any(r.search(body) for r in _CORRECTIONS)):
        body, previous, clear = _correction(body, subject) if not tentative else (body, "", False)
        op, reason, confidence = "correct", "本人明确纠正旧说法" if clear else "旧值或修改范围需复核", .97 if clear else .74
    elif extend:
        op, reason, confidence = "extend", "本人补充已有内容", .96 if subject else .74
    elif save:
        op, reason, confidence = "remember", "本人明确要求记住", .99
    elif report and _SUPERSEDED.search(body):
        # Old and new policies in free prose cannot identify a single revision.
        kind = "fact"
        op, reason, confidence = "propose", "新旧说法同时出现，需要核实变更对象", .72
    elif implied and not (confirm or verified or decision or preference or rule or result or repeat):
        kind = implied
        op, reason, confidence = "propose", "口语陈述或工作经验，需要本人复核", .72
    elif confirm or verified or decision or preference or rule or result:
        op, reason, confidence = "confirm", "本人明确陈述或确认", .97
    elif repeat:
        op, reason, confidence = "repeat", "重复表达的候选习惯，需跨独立轮次累计", .60
    elif (lesson or relation or handoff or knowledge or evidence
          or _INFORMAL.search(body) and not _NOT_EVIDENCE.search(body)):
        op, reason, confidence = "propose", "经验、关系或业务资料需要核实", .72
    elif observed:
        kind = observed
        op, reason, confidence = "propose", "口语中的惯例、约束或核验结果，需要本人复核", .65
    else:
        return None
    return dict(op=op, kind=kind, title=subject or body[:80], body=body, subject=subject,
                previous=previous, confidence=confidence, reason=reason)


_STAGE = re.compile(
    r"试运行|试点|试用|试跑|联调|预演|验收|投产|上线|下线|发布|撤版|回滚|交付|合并|"
    r"已(?:经)?(?:开发|实现|部署)|开发(?:已)?完成|进展|里程碑|交接|"
    r"(?:测试|回归|部署|构建|验证|实现|开发)(?:已经|已|均)?(?:通过|完成|成功|失败|结束|进度)|"
    r"(?:完成|通过|未过|开始)(?:了|全部)?(?:开发|测试|回归|部署|验证|实现|构建)|"
    r"\b(?:implemented|tested|deployed|released|delivered|rolled back|accepted|merged|"
    r"milestone|handoff|pilot|rollout|project (?:status|progress)|tests? (?:passed|failed))\b", re.I
)
_MENTION = re.compile(
    r"(?:分支|\bbranch\b)[ \t]*[:=]?[ \t]*([a-zA-Z0-9._/-]+)|"
    r"([a-zA-Z0-9._/-]{1,120})[ \t]*(?:分支|\bbranch\b)|"
    r"(?<![A-Za-z0-9_/])((?:feature|fix|hotfix|release|dev|codex)/[a-zA-Z0-9._/-]+)"
)


def branch_stage(origin, snippet):
    """Classify only accepted evidence, never use a branch as evidence of a stage."""
    item = analyze(origin, snippet)
    if not item or item["kind"] == "preference":
        return False
    return bool(item["kind"] == "event" or _STAGE.search(snippet)
                or item["kind"] == "decision" and re.search(r"项目|工程|\bproject\b", snippet, re.I))


def branch_compatible(text, branch):
    """A textual mention can veto, but cannot supply a checkout identity."""
    names = {s.rstrip(".") for m in _MENTION.findall(text) for s in m if s}
    return (not names or names == {branch}) and not re.search(
        r"分支|\bbranches?\b|\bbranch\b", _MENTION.sub("", text), re.I)


def safe_branch(value):
    """Narrower than Git syntax. Reject secrets, paths and opaque components."""
    return (isinstance(value, str) and 0 < len(value) <= 120
            and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*", value) is not None
            and value != "HEAD" and ".." not in value
            and not re.search(r"(?i)(?:^|/)(?:users|home|private|tmp|var|volumes|etc|root|opt|usr|mnt)/|"
                              r"(?:\.lock|\.)(?:/|$)|[0-9a-f]{16,}|\d{11,}", value)
            and not (_PRIVATE_PATH.search(value) or blocked(value) or _PRIVATE.search(value)))


def _items(origin, text):
    rows, seen = [], set()
    # Only associate a completed assistant action with proof in the immediately
    # following clause. Never join turns, speakers, lines, or a user directive.
    previous = None
    for index, raw in enumerate(_sentences(text)):
        key = _norm(raw).rstrip("。.!！;； ").casefold()
        if key in seen:
            previous = None
            continue
        item = analyze(origin, raw)
        if (not item and previous and verified_pair(previous, raw)
                and (previous + raw) in text):
            joined = previous[:-1] + "，" + raw
            item = analyze("assistant", joined)
            if item:
                raw = joined
        previous = raw if (not item and origin == "assistant" and raw.endswith("。")) else None
        if item:
            seen.add(key)
            priority = {"confirm": 1, "propose": 2, "repeat": 3}.get(item["op"], 0)
            rows.append((priority, index, raw))
    # Explicit saves and corrections take precedence over weak observations.
    # Keep original order so a same-turn correction still follows its claim.
    retained = sorted(sorted(rows)[:3], key=lambda row: row[1])
    return [dict(origin=origin, snippet=raw) for _, _, raw in retained]


def permitted_turn(user_text):
    """Check whole-turn privacy and refusals before any automatic processing."""
    return _permitted(user_text)


def _task_context(text):
    text = _norm(text)
    return not (_QUESTION.search(text) or _TEMPORARY.search(text)) and bool(_ACTION.search(text))


def eligible_turn(user_text):
    """Only the authenticated host may carry this boolean to the same turn's Stop."""
    if not _permitted(user_text):
        return False
    return bool(_items("user", user_text) or _task_context(user_text))


def extract_assistant(assistant_text):
    """Call only after verifying the same user's opt-in marker for this turn."""
    return _items("assistant", assistant_text) if _permitted(assistant_text) else []


def extract(user_text, assistant_text=""):
    if not _permitted(user_text):
        return []
    rows = _items("user", user_text)
    if len(rows) < 3 and (rows or _task_context(user_text)):
        known = {_norm(row["snippet"]).rstrip("。.!！;； ").casefold() for row in rows}
        additions = [row for row in extract_assistant(assistant_text)
                     if _norm(row["snippet"]).rstrip("。.!！;； ").casefold() not in known]
        rows += additions[:3 - len(rows)]
    return rows
