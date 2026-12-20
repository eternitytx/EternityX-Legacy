"""Paired keyword-source retrieval trial, using only a synthetic development set."""

import argparse
import importlib
import tempfile

from memory import Encoder, Store


# Title, body, positive query, related but unsupported query. We count source
# retrieval, not answer correctness. The labels include partial evidence.
CASES = [
    ("温室大棚控制", "自动灌溉使用湿度传感器，低于百分之四十五时开启。", "温室 灌溉 启动条件", "温室冷却剂的采购地"),
    ("摄像机校正", "导出原始素材建议使用高码率。", "摄像机 原片 输出设置", "摄像机电池的容量数据"),
    ("Vela", "离线导入统一改成分批同步。", "Vela 离线读取 策略", "Vela 固件内存用量"),
    ("Apollo 排版", "排版导出的样式采用宋体，页面方向为横向。", "Apollo 字体 页边设置", "Zephyr 排版文档"),
    ("素材评审", "设计稿验收要附客户端展示截图。", "设计稿交付标准", "设计稿的报价"),
    ("植物养护", "茉莉花放在阳台南侧，早春移植。", "茉莉花种植季节", "茉莉花施肥周期"),
    ("音乐播放器", "外接音箱支持蓝牙和 USB 两种模式。", "播放器外放连接方式", "播放器的维修政策"),
    ("索引检索", "导入数据使用离线分词，不走远程计算。", "离线索引是怎么做的", "离线索引使用哪种加密算法"),
    ("彩绘上色", "刷漆前将木板用砂纸打磨。", "彩绘上色前的准备步骤", "彩绘上色的价格"),
    ("岩石样本", "罐体标签由地质员和组长一起登记。", "岩石样本 标签登记人员", "岩石样本鉴定标准"),
    ("日历排班", "节假日值班需提前两周完成申请。", "排班的假日值守规定", "假日薪资申请流程"),
    ("打印机参数", "PhaseJet 打印机驱动由 IT 部统一更新。", "PhaseJet 驱动维护负责人", "UniPrint 驱动安装"),
    ("矿泉水采购", "纯净水按季度定，预订以供应商确认为准。", "矿泉水订购频率", "矿泉水取样化验"),
    ("Yuba 社团", "每月首次社团活动会公布经费余额。", "Yuba 财务公示", "Yuba 审批签字"),
    ("场馆音响", "混音台的电源刚换过", "场馆音响维护情况", "场馆音响用的是哪种无线协议？"),
]


def measure(api, store, actor):
    hits = weak = false_positives = 0
    for title, _, positive, negative in CASES:
        result = api.collect(store, actor, api.Request(query=positive))
        if result["sources"] and result["sources"][0]["title"] == title:
            hits += 1
            weak += int(result["needs_review"])
        false_positives += int(bool(api.collect(store, actor, api.Request(query=negative))["sources"]))
    print(api.__name__, "first", hits, "review", weak,
          "negatives with sources", false_positives, "pairs", len(CASES))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--modules", default="agent_ask")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as root:
        store = Store(root, Encoder(options.model))
        actor = store.auth(store.issue("tester", "lab", "Desk", "studio", True))
        for title, body, *_ in CASES:
            store.save(actor, dict(title=title, body=body))
        for name in options.modules.split(","):
            measure(importlib.import_module(name), store, actor)
