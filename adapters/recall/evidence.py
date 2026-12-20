"""Paired cues for *review only*. These cannot establish consent, identity or truth.

The caller checks the complete turn and each sentence before using this module.
A diagnostic needs an observed outcome. A repeated practice needs a speaker or
a workflow. Past tense or a keyword alone must not create a memory.
"""

import re

# The language of a report can also occur inside a request or hypothetical.
_PROSPECT = re.compile(
    r"等到|待我|想先|可不可以|似乎|或许|居然|竟然|没法确定|说不准|不清楚|搞不清|不知|"
    r"看着像|像是|估摸|搞不好|说不定|还要|没试|没跑|没测|没核|未验证|没确认|还不能|"
    r"暂时|临时|就这|这一回|这阵子|一直在等|打个比方|举个例子|听到|传言|据称|"
    r"你帮|能帮|帮忙|帮我|麻烦你|要不要|等我|等你|我想|我准备|我计划|我决定先试试|"
    r"^(?:先|请|再|现在先|给我|写一个|让我们|来个|把|将|等|做个|试试|记得帮|"
    r"继续|开始|打开|更新|整理|分析|统计|安排|看看|运行|修改|验证一下|检查一下|帮|测试一下|处理|"
    r"(?:这|那)(?:一)?(?:个|条|份|批|段|张|次|页|种|轮|套))|的话|赶紧|尽快|立刻|马上|今晚|明天|这周|今天"
)
_WORK = re.compile(
    r"项目|需求|功能|权限|组件|插件|交付|发布|发版|上线|上架|内测|公测|开工|投产|封版|全量|验收|"
    r"工具|服务|仓库|目录|文件|同步|备份|存档|数据|架构|接口|终端|设备|主机|机器|客户端|配置|部署|运行|"
    r"字体|对齐|操作|预览|界面|复现|依赖|命名|交互|环境|语言|时钟|联调|事件|"
    r"页面|画面|视图|窗口|标签|列表|入口|切换|提示|弹窗|按钮|快捷键|图标|输入框|链接|表格|表单|"
    r"安装|导出|构建|导入|压缩|升级|迁移|版本|首版|补丁|测试|回归|签名|审核|打包|恢复|修复|"
    r"账号|网关|索引|缓存|任务|记录|交接|进度|文档|材料|报告|清单|模板|脚本|代码|开发|设计|系统|审批|"
    r"收款|退款|订单|结算|销售|计费|报表|排班|流水|发票|成本|库存|业绩|考勤|客户|资产|台账|统计|口径"
)
_CHECK = re.compile(
    r"复核|验证|实测|试过|试了|测过|测了|查过|查了|核过|对过|核实|核对|测量|实际|亲自|逐[项页行条个一份]|"
    r"重现|重做|复现|排查|复查|比对|对照|反复|轮流|分别用|换了|调换|重复|连跑|跑过|重启后|"
    r"连着|对齐过|测明白|同一(?:个|批|台|份|组|套)|[两三四五六七八九十0-9]+(?:遍|轮|次|回|处)|"
    r"验算|校验|抽查|抽检|项测试|测试用例|(?:连续|重复|再)(?:打|点|运行|传|录入|切换|开|登录|调用)|"
    r"重开|重新打开|比较过|读回|回读|比过|点过|试用过|检查过|检测过|跑了|看过|试验过|检查了|试装过|"
    r"(?:[两三四五六七八九十0-9]+(?:遍|轮|次|组|处|套|台|种|份)).{0,16}(?:都|只|同|分别|均|全)"
)
_DONE = re.compile(
    r"已(?:按|签约|签订|推出|重建|关闭|开通|发布|停用|替换|更新|迁移|录入|立项|归档|处理|收尾|上线)|修好了|补好了|"
    r"已经|刚刚|我刚|我把|我将|全部|现已|做完|签字|签收|移交|已(?:把|将|完成|做|改|修|换|同步|交|验|过)|"
    r"[\u3400-\u9fff]{2,12}(?:过了|完了|好了|完成|齐了|上了|回了|成功|正常了|校验过|试过|试装过)|"
    r"(?:修复|完成|测试|重建|排查|调换|核对|对齐|处理|复现|换|跑|测|试|检验|调整|做|建|安装|更新|补|迁|导入|导出)了"
)
_OBSERVED = re.compile(
    r"确实|正常|成功|生效|无误|能用|正确|通过|一致|确认|核实|验证|核对|证实|达标|符合|对得上|"
    r"只(?:生成|显示|能看|能访问|能读|能写|收到|保留|执行)|都从|均能|被拦截|已拦截|如期|准确|全数通过|"
    r"均通过|都过了|全过了|全都能|都恢复|都留下|都保留|能逐条|逐一验证|对齐了|确认为|证明|"
    r"找到了|都(?:对|在|有|能|可|已|保留|按|显示|是|走|打开|恢复)|均(?:有|能|可|已)|不再|仍然|只要|恢复了|复现了"
)
_FAILURE = re.compile(
    r"异常|乱码|漏掉|失败|报错|错误|错位|空白|错乱|花屏|错行|重复|无法|丢失|丢掉|读不到|"
    r"找不到|失效|离线|崩溃|延迟|闪退|没反应|损坏|不生效|卡死|卡住|不显示|打不开|断开|中断|超时|"
    r"会挂|出错|出问题|看不到|用不了|断网|丢了|空白页|缺失|白屏|错乱|损坏|冲突|重复出现"
)
_REMEDY = re.compile(
    r"(?:关|禁|停|去掉|删|换|改|清|重新|重建|重置|开启|调整|修|升级|恢复|移|退|加|补|切|转|删除|重启|拆)"
    r".{0,36}(?:即可|就好|解决|正常|恢复|通过|不再|消失|没再|能用|就能|修好|有效|成功|没问题|生效|才行|都过了|全过了)"
)
_STABLE = re.compile(
    r"往后|之后都|以后|今后|始终|从来|向来|平时|常年|一直|一向|通常|总会|总得|总是|往往|一贯|"
    r"老是|一律|每回|每逢|每当|每[周月季年晚]|只要是|固定|永远|几乎都|凡是|连续.{0,6}次|几年来|"
    r"每(?:个|份|次|条|轮|天|笔|单|项|批|版)|多年来|这些年|这几年"
)
_CONSTRAINT = re.compile(
    r"只能|必须|不能|不许|不得|严禁|优先|才(?:能|准|可以|改|放|给|允许|算|发|合并|提交|上线|动)|"
    r"硬要求|规矩|一概|一律|照办|遵循|都要|都得|只要|都不|禁止|只允许|只认|不接受|"
    r"接着|统一|常用|排最|尽量|从不|顺序|至少|少不了|只用|之前先|先.{1,42}再|后再|只看|才让|才会|"
    r"得先|定了个规矩|有个要求|有个惯例|按照|按规定|照旧|照这个|一向|不允许|保留原|别再|只留|交给|标准做法|才行"
)
_SELF = re.compile(r"我(?:自己|们|家|个人|的|这边|这儿)?|对我来说|在我看来|咱们")
_CHOICE = re.compile(
    r"最在意|最关心|更看重|不要再给我|比较在意|我不爱|我就爱|我只要|我宁愿|我喜欢|我讨厌|我最怕|"
    r"我(?:们)?(?:都|常|总|会先|一般)|给我|习惯|偏爱|倾向|更愿意|不习惯|惯例|"
    r"我.{1,15}(?:先|通常|一般|不太爱|能接受|更愿|习惯|默认|固定)|向来|一贯|从来|先.{1,42}再|这么[发做写]|让我|给我写"
)
_BINDING = re.compile(
    r"负责|给.{1,12}管|归.{1,12}(?:组|管|负责|维护)|由.{1,12}(?:接手|跟|管|维护|负责)|"
    r"部署在|运行在|连到|连接|走的是|访问的|安装在|是走|实际在|对应|指向|属于|对接|代表|"
    r"也叫|叫做|另一个名字|是同一|代号|别名|专用|专门用|共用|放在|负责的|接的是|连的是|自动|运行|归属|装着|走的是|"
    r"是.{1,16}的(?:入口|机器|目录|主机|服务)"
)
_MEANING = re.compile(r"指的是|仅指|专指|只指|都指|是指|默认指|统一算|算作|定义为|口径是|算在|不计入|计入|包含|不含|不包括|排除|不算|才算|表示|代表|一直包括")
_OLD = re.compile(r"之前|以前|上次|旧的|上回|刚才|原来|原先|当初|上一版|讲反了|说反了|记反了|说错了|搞错了|撤了|作废了|废弃了|停用了")
_NEW = re.compile(r"从现在|现在|已经|取代|替换|正式|以后|今后|往后|改用|不再|换成|改成|专门|更名|改名|应该改|实际|才是|才叫|讲反了|说反了|说错了")
_CORRECTED = re.compile(
    r"(?:我|你|之前|上回|上次|原先|刚才|先前|最初).{0,20}(?:弄反|说反|写错|记反|理解错|弄错|说错|有误|不对)"
    r"了?,.{1,30}(?:是|为|负责|承担|归|叫|在|应当|应该|实际|才对|不再|改|要|用|按)"
)
_DATE = re.compile(r"(?<!\d)20\d\d\s*(?:[./-]|年)\s*\d{1,2}\s*(?:[./-]|月)\s*\d{1,2}(?!\d)")


def observed_kind(origin, body):
    """Require independent clues. No outcome of this function permits activation."""
    if not 10 <= len(body) <= 216 or _PROSPECT.search(body):
        return None
    work = _WORK.search(body)
    check = _CHECK.search(body)
    done = _DONE.search(body)
    observed = _OBSERVED.search(body)
    if _FAILURE.search(body) and _REMEDY.search(body) and check and (origin == "user" or done):
        return "experience"
    if work and check and done and observed and "," in body:
        return "event"
    if origin != "user":
        return None
    if _CORRECTED.search(body):
        return "fact"
    stable = _STABLE.search(body)
    personal = _SELF.search(body)
    if (work or check or personal) and _OLD.search(body) and _NEW.search(body) and "," in body:
        return "fact"
    if work and _CONSTRAINT.search(body) and re.search(
            r"正式改|统一按|定了个规矩|立了规矩|明确约定|试行转正|制度|标准|定义|固定|生效", body):
        return "decision"
    if work and _DATE.search(body) and done:
        return "event"
    if check and _BINDING.search(body) and (personal or work) and "," in body:
        return "entity"
    if _MEANING.search(body) and (personal or work and (stable or _CONSTRAINT.search(body))):
        return "fact"
    if _CONSTRAINT.search(body) and (stable or work and (
            personal or ("," in body and re.search(r"规矩|只能|惯例|不允许|只认|只允许|硬要求", body)))):
        return "decision"
    if personal and (stable or re.search(r"最(?:关心|在意|看重|反感|讨厌|偏爱)", body)) and _CHOICE.search(body):
        return "preference"
    return None


def verified_pair(action, result):
    """Keep an immediately adjacent check only when its action lacks proof by itself."""
    return bool(len(action) + len(result) <= 175 and _WORK.search(action)
                and _DONE.search(action) and _CHECK.search(result) and _OBSERVED.search(result)
                and not _PROSPECT.search(action) and not _PROSPECT.search(result))
