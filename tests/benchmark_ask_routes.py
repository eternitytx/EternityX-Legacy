"""Standalone synthetic retrieval trial. Run from repo root as described in docs/ask-routes.md."""

import argparse
import importlib
import math
import statistics
import tempfile
import time

from memory import Encoder, Store


# The last column is a literal supporting span, not just the expected note ID.
CASES = [
    ("花房浇灌", "兰花要等基质干了再浇水，冬季间隔十天。", "天冷的时候隔多久给兰花补一次水来着？", "十天"),
    ("交通费报销", "打车票要和出差申请一起上传到财务系统。", "上回说坐出租车的发票还要附带啥材料？", "出差申请"),
    ("读书会场地", "下个月的文学沙龙改到白塔图书馆二层。", "下一场读书会我们约在哪儿见面？", "白塔图书馆"),
    ("照片归档", "相机原片依拍摄年月分目录，保留 RAW。", "我拍完照之后原始文件是按什么规则收起来的？", "拍摄年月"),
    ("无障碍界面", "正文默认字号要调到十八磅，方便老人阅读。", "为了让长辈看清，正文的字该有多大？", "十八磅"),
    ("钥匙交接", "库房备用钥匙由夜班领班保管。", "仓库多出来的那把钥匙交给谁了？", "夜班领班"),
    ("热饮偏好", "午后喝咖啡只选低因，晚上不喝。", "我下午点咖啡的时候有啥讲究？", "低因"),
    ("灯光排练", "演出前一晚在小剧场做灯光联排。", "灯光联排", "小剧场"),
    ("自行车通勤", "骑车上班碰到下雨就换乘地铁二号线。", "要是雨天没法骑车去公司，我一般怎么走？", "地铁二号线"),
    ("快递签收", "周末寄来的包裹请值班室代收。", "星期六送到的快递能放哪儿？", "值班室"),
    ("旧书捐赠", "旧教材交到北门志愿服务站，不收练习册。", "不用的课本拿去哪里捐？", "北门志愿服务站"),
    ("片尾字幕", "合作单位按拼音顺序排列，出品人单独一行。", "影片结束的时候合作单位怎么排序来着？", "拼音顺序"),
    ("沙盘模型", "沙盘运输前必须先拆下树木，泡棉单装。", "搬运沙盘之前得先做什么？", "拆下树木"),
    ("退款流程", "重复扣款要先核对流水，再原路退回。", "如果钱被扣了两遍应该怎么办？", "核对流水"),
    ("夜间噪音", "夜里十点以后练琴要戴耳机。", "晚上几点开始弹琴不能外放？", "十点"),
    ("图例配色", "地图里河流使用青色，山路使用棕色。", "之前地图上表示河流用的是哪种颜色？", "青色"),
    ("周四晨会", "团队早会取消口头汇报，改用三行简报。", "晨会的汇报方式有过什么变化？", "三行简报"),
    ("镜头保管", "镜头放在防潮箱，湿度维持在四成。", "镜头放哪儿才不会受潮？", "防潮箱"),
    ("境外漫游", "出国前先开通国际漫游，落地后再买流量包。", "去国外之前手机网络需要提前办什么业务？", "国际漫游"),
    ("展览搭建", "展板过高会遮挡视线，因此改成横版。", "当时为什么没继续用竖着的展板？", "遮挡视线"),
    ("午餐预订", "工作日午饭最迟上午十点前订餐。", "中午吃饭的订单最晚什么时候交？", "十点"),
    ("场刊校样", "编号 proof-708 的样张缺少封底。", "proof-708 有什么问题？", "缺少封底"),
    ("录音存储", "原声母带以 FLAC 保存，试听才用 MP3。", "录音存储", "FLAC"),
    ("博物馆预约", "2026-08-02 上午参观陶瓷展。", "2026-08-02 博物馆预约", "陶瓷展"),
]
NEGATIVES = [
    "有没有讲过火星上种菜的成本？", "篮球场的消防栓在哪里？", "我订的机票可以退吗？",
    "如何给盆栽玫瑰施肥？", "proof-709 的封面颜色", "2026-08-03 博物馆预约",
    "明天会下雪吗？", "谁知道合同公章的编号？", "怎么换自行车轮胎？",
    "宠物医院什么时候开门？", "上一次的检查", "2026年8月2日",
]


# A second batch for checking generalization with a larger set of distractors.
EXTRA = [
    ("羽绒服保养", "厚外套清洗后要低温烘干，再轻轻拍松。", "冬天穿的羽绒服洗完了该怎么弄？", "低温烘干"),
    ("电池回收", "废电池放在一层前台旁边的绿色桶。", "用完的干电池丢到哪儿比较合适？", "绿色桶"),
    ("阅读灯", "床头灯选暖光，睡前亮度设为两档。", "看书快睡觉时我喜欢把灯调多亮？", "两档"),
    ("面包配送", "提前一天通知烘焙店，周日暂停送货。", "礼拜天能收到店里送来的面包吗？", "周日暂停送货"),
    ("访谈纪要", "受访者要求隐去职业，仅保留化名。", "那次采访对方不愿意公开什么信息来着？", "隐去职业"),
    ("租车取车", "携带驾照原件，在机场地库领取车辆。", "落地以后到哪儿去拿租来的车？", "机场地库"),
    ("雨棚维修", "楼顶雨棚的螺丝生锈，已报物业更换。", "上次联系物业是因为楼上的什么坏了？", "螺丝生锈"),
    ("打印规范", "合同双面打印，盖章页另起一张。", "签约材料是正反面印还是单面印？", "双面打印"),
    ("小提琴课程", "孩子每周三放学后去文化馆学小提琴。", "小朋友一星期里哪天要去上琴课？", "周三"),
    ("回程车票", "返程动车改签到了周二上午。", "回来那趟高铁后来换到啥时候了？", "周二上午"),
    ("纪念册封面", "相册外皮用浅灰布料，不要烫金。", "纪念册封面选的什么材质？", "布料"),
    ("订花备注", "毕业典礼的花束以向日葵为主。", "给毕业生准备的是哪种花？", "向日葵"),
]
EXTRA_NEGATIVE = [
    "羽绒服的购买价格是多少？", "雨棚采用哪种防水涂层？", "上个月车险交了多少钱？",
    "客厅的吊灯是什么牌子？", "小提琴是谁送给孩子的？", "哪次访谈谈到了粮食产量？",
    "我上次去海岛拍婚纱照是哪天？", "仓储编号 bin-99999 记了什么？",
]


def trial(store, actor, module, mode, verbose, challenge):
    engine = importlib.import_module(module)
    options = {} if mode == "baseline" else {"depth": mode}
    def run(query):
        return engine.collect(store, actor, engine.Request(query=query, **options))

    run("灯光联排")
    elapsed = []
    first = found = empty = bad = reviewed = 0
    examples, negative = (EXTRA, EXTRA_NEGATIVE) if challenge else (CASES, NEGATIVES)
    for title, _, query, span in examples + [("", "", q, "") for q in negative]:
        start = time.perf_counter_ns()
        result = run(query)
        elapsed.append((time.perf_counter_ns() - start) / 1e6)
        sources = result["sources"]
        if title:
            correct = [s["title"] == title and span in s["excerpt"] for s in sources]
            first += int(any(correct[:1]))
            found += int(any(correct))
            empty += int(not sources)
            reviewed += int(any(correct) and result["needs_review"])
        else:
            bad += int(bool(sources))
        if verbose:
            print(query, [s["title"] for s in sources], result["needs_review"])
    print(mode, "first", first, "found", found, "empty", empty, "reviewed hits", reviewed,
          "negative with sources", bad, "median/p95 ms", round(statistics.median(elapsed), 2),
          round(sorted(elapsed)[math.ceil(.95 * len(elapsed)) - 1], 2), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--modes", default="fast,auto,smart,deep,explore")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--challenge", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root:
        store = Store(root, Encoder(args.model))
        actor = store.auth(store.issue("demo", "lab", "Studio", "studio", True))
        for title, body, *_ in CASES:
            store.save(actor, dict(title=title, body=body))
        if args.challenge:
            for title, body, *_ in EXTRA:
                store.save(actor, dict(title=title, body=body))
            for i in range(300):
                category = ("织物", "乐器", "纸张", "家具", "照明", "影像")[i % 6]
                store.save(actor, dict(title=f"{category}入库 bin-{i}",
                                       body=f"仓储编号 bin-{i}，第{i % 15}层货架。"))
        for mode in args.modes.split(","):
            trial(store, actor, "before_ask" if mode == "baseline" else "agent_ask", mode, args.verbose, args.challenge)
