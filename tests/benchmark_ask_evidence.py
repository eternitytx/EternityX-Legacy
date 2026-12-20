"""Paired synthetic source-and-quote benchmark. Only uses a disposable Store."""

from argparse import ArgumentParser
from dataclasses import dataclass
import json
import statistics
from tempfile import TemporaryDirectory
from time import perf_counter_ns

import agent_ask
from memory import Encoder, Store


@dataclass(frozen=True)
class Case:
    title: str
    body: str
    query: str
    excerpt: str
    negative: str


PAD = "每次参观应站在警戒线外，落雨时领取雨披。" * 34
CASES = [
    Case("民俗馆", "民俗馆门票和开放事宜另行公布。" + PAD + "本季优惠票价二十五元。", "民俗馆门票多少钱？", "二十五元", "民俗馆周日负责人是谁？"),
    Case("青芸展馆", "青芸展馆的照片墙已移走。" + PAD + "每周二开放。", "青芸展馆何时开放？", "每周二", "青芸展馆是否出售画册？"),
    Case("文学分会", "文学分会由兼职人员轮值。" + PAD + "本期报名由小陈负责。", "文学分会本期报名谁负责？", "小陈", "文学分会会长是谁？"),
    Case("校刊校对", "最后用纸选定再生纸。", "校刊校对的结果是什么？", "再生纸", "校刊校对的负责人是谁？"),
    Case("自动样品", "流水批次 A-240，纸箱过大，退一箱。", "A-240", "退一箱", "B-240"),
    Case("空调安排", "2026-07-08 隆暑培训先开启大厅地暖。", "2026年7月8日 隆暑培训", "开启", "2026年8月7日 隆暑培训"),
    Case("展厅保管", "左侧礼品柜用二号锁，右侧用三号。", "展厅保管 左侧礼品柜", "二号锁", "展厅保管的备用钥匙在哪里？"),
    Case("展板", "海外订单走快线。", "海外订单有哪些要求？", "快线", "海外订单的保费是多少？"),
    Case("奶泡机清洗", "本月清洗安排在周六。", "奶泡机清洗计划呢？", "周六", "奶泡机的功率多少瓦？"),
    Case("教室门锁", "门锁挂在东面的墙上。备用铃铛价值二十元。", "教室门锁在哪里？", "东面", "教室门锁多少钱？"),
    Case("返回单", "发票编号 EV-09 核实无误，单据存档。", "EV-09 发票编号", "核实无误", "EV-90 发票"),
    Case("预约调整", "蓝队比赛每周三举行，近期改为周一。", "蓝队比赛近期调整", "改为周一", "蓝队比赛地点在哪里？"),
    Case("门口展厅", "春季展览的布展费用待确认。" + PAD + "宣布春季展览预算三万元。", "春季展览预算多少？", "三万元", "春季展览的赞助方是谁？"),
    Case("对讲室规范", "不要直接沿墙拉线。开灯前必须拿到管理员签字。", "对讲室规范 开灯条件", "签字", "对讲室规范 什么颜色？"),
    Case("Lark 企业版", "新建任务前需要管理员允许。", "Lark 任务 权限", "管理员", "Lark 的数据库地址是什么？"),
    Case("夏季装置", "故障事件报告编号 FU-88，本次检修完成。远程升级未通过。", "FU-88 的检修完成了吗？", "本次检修完成", "FU-88 的升级包在哪里？"),
    Case("研究组出行", "2026-03-04 研究组去北翼。" + PAD + "2026-03-06 研究组转至新展台。", "3月6日研究组出行", "新展台", "2026-04-06 研究组出行"),
    Case("棕榈灌溉", "绿化灌溉请按照值班表之后进行。", "棕榈灌溉怎么安排？", "值班表", "棕榈灌溉的报价？"),
    Case("塑形发泡", "配方 D-18 与 D-20 均禁止浸水。", "D-18 禁止浸水", "禁止浸水", "D-18 禁止接触空气"),
    Case("Pavo 房间预定", "蓝色门牌的音乐室每周二空闲。", "Pavo 音乐室 空闲时间", "周二", "Zeno 音乐室 空闲时间"),
    Case("纸箱标签", "纸箱标签采用蓝底白字。", "纸箱标签用的什么颜色？", "蓝底白字", "纸箱标签每张多少厘米？"),
    Case("屋顶新装饰", "挂旗颜色取暖黄，横幅颜色取纯黑。", "屋顶新装饰 挂旗颜色", "暖黄", "屋顶新装饰 挂旗材料"),
    Case("尺寸规范", "开口按照二十厘米处理。", "尺寸规范 开口", "二十厘米", "尺寸规范的起草人？"),
    Case("冬季预案", "展台底下有防滑垫。", "冬季预案里防滑垫的位置？", "展台", "冬季预案中谁负责看管展台？"),
]


# Authored after the paired development run. Keep these inputs and scoring
# frozen, including hard cases that fail on the initial pass.
FILL = "本次换班按上周通知进行。各项登记在闭园前统一复查。" * 24
HOLDOUT = [
    Case("鹤林南线", "南线缆车从六月起临时停运，改乘白色摆渡车。", "鹤林南线缆车停了坐什么？", "白色摆渡车", "鹤林南线接驳车从几点发车？"),
    Case("鹤林北线", "北线观光车沿湖行驶，每隔二十分钟开一班。", "鹤林北线观光车发车间隔几分钟？", "二十分钟", "鹤林北线观光车有多少座位？"),
    Case("复材入库", "抽样记录 Y-317 全部完好，收到十二箱树脂。", "Y-317 树脂收到几箱？", "十二箱", "Y-371 树脂收到几箱？"),
    Case("复材出库", "抽样记录 X-317 已完成，南侧货架留了两箱。", "X-317 留了什么？", "两箱", "X-317 的收货人是谁？"),
    Case("计时器使用", "跑团发放的电子表要在终点拱门边交还。", "跑完步在哪里归还计时设备？", "终点拱门", "计时器赔偿费用是多少？"),
    Case("跑团大巴", "集合先核对车牌。" + FILL + "跑团返程大巴的出发时间改成周日早上八点。", "跑团大巴什么时候返程？", "早上八点", "跑团大巴返程的乘车地点在哪里？"),
    Case("本季饮品", "杏仁奶只加一勺蜂蜜，可选热饮。", "本季杏仁奶用什么调甜？", "蜂蜜", "本季杏仁奶多少钱？"),
    Case("儿童节目", "木偶剧结束后，舞台道具统一放进西边储物间。", "木偶剧演完把道具放哪？", "西边储物间", "木偶剧演出时长为多少分钟？"),
    Case("老窑瓷片", "老窑瓷片样本按厚度分组，最薄的一片只有三毫米。", "老窑瓷片最薄几毫米？", "三毫米", "老窑瓷片的产地在哪里？"),
    Case("水科夜课", "2027/2/9 讲授潮汐。" + FILL + "2027/2/16 夜课改讲地下径流。", "2027年2月16日水科夜课讲什么？", "地下径流", "2027年2月19日水科夜课讲什么？"),
    Case("松果领养", "报名后将领养凭证邮寄到校，运费由园方承担。", "松果领养后邮费谁出？", "园方承担", "松果领养凭证的编号是什么？"),
    Case("夕照摄影课", "日落前半小时在石桥东侧集合，带上三脚架。", "夕照摄影集合地点", "石桥东侧", "夕照摄影课的学费是多少？"),
    Case("西风车间", "旋钮左转降低亮度，长按关机。", "西风车间如何把灯调暗？", "左转降低亮度", "西风车间的灯泡是多少瓦？"),
    Case("霜降采样", "交接单 #617 遗失，组长让我重新填写两份。", "#617", "重新填写两份", "#671"),
    Case("Nivo 游记", "Nivo 中的相册封面可通过长按照片更换。", "Nivo 相册 更换封面", "长按照片", "Tomo 相册 更换封面"),
    Case("物流收据", "行李寄存票每张六元，寄存期限不限。", "行李寄存票要多少钱？", "六元", "行李寄存处的位置在哪儿？"),
    Case("细绒布清洗", "请冷水手洗。禁止使用烘干机。", "清洗细绒布时不能用什么？", "禁止使用烘干机", "细绒布清洗的水温是多少度？"),
    Case("候鸟调查", "上个月记录到四种水鸟，以鸬鹚居多。", "候鸟调查里哪种水鸟最多？", "鸬鹚", "候鸟调查报告由谁执笔？"),
    Case("Harbor map", "The map is pinned inside the yellow cabinet.", "Where is the harbor map?", "yellow cabinet", "How much does the harbor map cost?"),
    Case("潮汐钟", "潮汐钟 v2.14.7 修复闰月读数偏差。", "潮汐钟 v2.14.7 改动", "闰月读数偏差", "潮汐钟 v2.14.8 改动"),
]


def trial(name, ask, cases, *, verbose=False):
    # One positive topic per note. Matching only the heading is insufficient.
    elapsed = []
    first = found = reviewed = rejected = extra = 0
    ask(cases[0].query)
    for case in cases:
        for negative, question in ((False, case.query), (True, case.negative)):
            start = perf_counter_ns()
            result = ask(question)
            elapsed.append((perf_counter_ns() - start) / 1e6)
            sources = result["sources"]
            if negative:
                if verbose and sources:
                    print(name, "unexpected source", question, sources[0]["title"])
                rejected += int(not sources)
                continue
            correct = [s["title"] == case.title and case.excerpt in s["excerpt"] for s in sources]
            if verbose and not any(correct[:1]):
                print(name, "first missed", question, [s["title"] for s in sources])
            first += int(any(correct[:1]))
            found += int(any(correct))
            reviewed += int(any(correct) and result["needs_review"])
            extra += sum(not match for match in correct)
    print(json.dumps(dict(mode=name, pairs=len(cases), first=first, any_hit=found,
                          reviewed_hits=None if name == "context" else reviewed, other_excerpts=extra, rejected=rejected,
                          median_ms=round(statistics.median(elapsed), 2),
                          p95_ms=round(sorted(elapsed)[(95 * len(elapsed) - 1) // 100], 2))))


def main():
    parser = ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--baseline", action="store_true", help="Also run a local before_ask.py copy")
    parser.add_argument("--context", action="store_true", help="Include automatic context for comparison")
    parser.add_argument("--verbose", action="store_true", help="Print missed targets and unexpected sources")
    parser.add_argument("--holdout", action="store_true", help="Use the post-development paired examples")
    args = parser.parse_args()
    cases = HOLDOUT if args.holdout else CASES
    with TemporaryDirectory() as home:
        store = Store(home, Encoder(args.model))
        owner = store.auth(store.issue("owner", "lab", "Fixture", "studio", True))
        reader = store.auth(store.issue("owner", "lab", "Reader", "read", True))
        for case in cases:
            assert case.excerpt in case.body
            store.save(owner, dict(title=case.title, body=case.body))

        if args.baseline:
            import before_ask
            trial("baseline", lambda q: before_ask.collect(store, reader, before_ask.Request(query=q)), cases, verbose=args.verbose)
        for mode in ("fast", "smart", "deep", "explore", "auto"):
            trial(mode, lambda q: agent_ask.collect(store, reader, agent_ask.Request(query=q, depth=mode)), cases, verbose=args.verbose)
        if args.context:
            def context(question):
                rows = store.context(reader, question)["items"]
                return dict(sources=[dict(title=r["title"], excerpt=r["content"]) for r in rows],
                            needs_review=False)

            trial("context", context, cases, verbose=args.verbose)


if __name__ == "__main__":
    main()
