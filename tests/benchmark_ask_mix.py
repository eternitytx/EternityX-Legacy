"""Paired long-document Ask benchmark. Setup and metrics in docs/ask-routes.md."""

import argparse
import importlib
import math
import statistics
import tempfile
import time

from memory import Encoder, Store

# Each question has three separately sourced answers. The answer label must
# appear in the cited span of the right record. A matching heading isn't enough.
CASES = [
    ("带小朋友去山里露营，到了晚上保暖该准备些什么来着？", [
        ("亲子露营清单", "山上过夜时，小朋友的睡袋舒适温标建议选零度。"),
        ("秋游物资说明", "儿童在营地睡觉容易着凉，帐篷底下要铺泡沫防潮垫。"),
        ("山地夜宿保暖", "入夜前给孩子换掉汗湿的衣服，并准备抓绒帽。")]),
    ("剧本围读之前，演员们还得提前做哪些功课？", [
        ("剧本围读准备", "演员须标出角色登场前的情绪变化。"),
        ("导演的短信", "下次围读，大家带上打印好的台词本。"),
        ("排练前的功课", "第一次读剧本前，演职人员需查清故事的历史背景。")]),
    ("新同事加入以后工位上的电脑该怎么配置才方便办公？", [
        ("入职电脑配置", "在工作站安装绘图软件和公司字库。"),
        ("技术支持须知", "新同事使用电脑办公前，先把系统语言设为简体中文。"),
        ("新员工工位", "给新来同事的电脑配好双屏扩展。")]),
    ("想让室内拍的人像明暗更自然，我上次是如何布光的？", [
        ("室内人像布光", "让模特侧向窗户，使用柔光帘。"),
        ("拍摄复盘", "影棚里拍人时，暗部靠白色反光板补光。"),
        ("人物摄影笔记", "屋里拍肖像尽量不用机顶直闪，光线会柔和一些。")]),
    ("上次谈的社区义卖活动，结束之后剩下的东西应该往哪里送？", [
        ("义卖余货去向", "活动结束后，未售出的书送街道阅览室。"),
        ("捐助约定", "社区义卖后多余的衣服交公益站。"),
        ("收摊交接单", "爱心集市剩余的玩具转给儿童之家。")]),
    ("要是突然停电了，水族箱里养的鱼怎么维持氧气供应？", [
        ("鱼缸断电处理", "家里停电时打开蓄电池气泵。"),
        ("水族箱应急供氧", "缺电情况下要停止投食以减少耗氧。"),
        ("养鱼心得", "断电期间用水瓢反复扬水来增氧。")]),
    ("书稿送去印刷以前，有哪些排版细节还得再核对一下？", [
        ("书稿印前检查", "目录页码要和各章起始页逐一校对。"),
        ("排版交接", "印刷前复查图片出血线。"),
        ("出版注意事项", "送印前检查内文是否存在孤行。")]),
    ("做长途火车旅行的时候，有什么办法能让我在车上睡得好点？", [
        ("火车旅行睡眠", "乘坐夜班火车时带遮光眼罩。"),
        ("过夜小贴士", "长途列车上戴降噪耳塞休息。"),
        ("卧铺出行", "上车后先把闹钟调成震动，睡前少喝水。")]),
]
NEGATIVE = [
    "2025-04-18 的义卖余货去向是什么？", "印前检查 proof-993 的书稿排版进展？",
    "露营睡袋售价是多少？", "附近公园有哪些观鸟路线？", "上周的油画估价是多少？",
    "到底该怎么做酸奶？", "新员工工位电脑的价格是多少？", "新机场的登机口号码是多少？",
]
FILLER = [
    "整理小组汇总本季度日常简报，归档前先核实签收单，未收到原件时暂存复印件。",
    "场地维修期间图书角照常开放，走廊指示牌已经移到大厅入口，周二请换回旧位置。",
    "后勤组本周收齐各部门领用表，分区存档，下一轮盘点包含文具、纸张与礼品袋。",
    "返程前由值班员负责清点随身物品，寄存柜内遗留物品移至服务台，次日登记。",
]


def populate(store, actor):
    truth = []
    with store.db(True) as db:
        for index, (_, notes) in enumerate(CASES):
            expected = {}
            for j, (title, span) in enumerate(notes):
                paragraphs = [FILLER[(index + j + k) % 4] for k in range(28)]
                paragraphs.insert((2, 14, 27)[j], span)
                row = store.save(dict(actor, client=f"Desk{j}"), dict(
                    title=title, body="\n".join(paragraphs)), transaction=db)
                expected[row["id"]] = span
            truth.append(expected)
        for i in range(240):
            store.save(actor, dict(title=f"工作日志 {i}", body=f"第{i}号交接。{FILLER[i % 4]}"), transaction=db)
    return truth


def measure(module, store, actor, truth, verbose):
    api = importlib.import_module(module)
    def run(q):
        return api.collect(store, actor, api.Request(query=q))

    run("工作日志")
    elapsed = []
    top = [0, 0, 0]
    bad = extra = 0
    for i, query in enumerate([x[0] for x in CASES] + NEGATIVE):
        begin = time.perf_counter_ns()
        data = run(query)
        elapsed.append((time.perf_counter_ns() - begin) / 1e6)
        src = data["sources"]
        if i >= len(CASES):
            bad += int(bool(src))
        else:
            hits = [s["id"] in truth[i] and truth[i][s["id"]] in s["excerpt"] for s in src]
            for j, k in enumerate((1, 3, 5)):
                top[j] += sum(hits[:k])
            extra += len(src) - sum(hits)
            if verbose:
                for s, good in zip(src, hits):
                    if not good:
                        print("miss",s["title"],truth[i].get(s["id"]),s["excerpt"][:34],s["excerpt"][-34:])
        if verbose:
            print(i, [s["title"] for s in src])
    print(module, "correct excerpts @1/3/5", top, "other excerpts", extra, "negatives", bad,
          "median/p95 ms", round(statistics.median(elapsed), 2),
          round(sorted(elapsed)[math.ceil(.95 * len(elapsed)) - 1], 2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--modules", default="before_mix,agent_ask")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root:
        store = Store(root, Encoder(args.model))
        actor = store.auth(store.issue("tester", "lab", "Desk", "studio", True))
        truth = populate(store, actor)
        for module in args.modules.split(","):
            measure(module, store, actor, truth, args.verbose)
