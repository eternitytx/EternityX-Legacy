"""Reproducible local retrieval check. All records are synthetic; no client profiles are read."""

import argparse
import json
import math
import os
import resource
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from memory import Encoder, Store

CORPUS = [
    ("项目设备", "青枫项目计划部署到一台 Mac mini M4，内存 16GB。"),
    ("系统主题", "界面应当同时支持浅色和深色外观。"),
    ("索引方式", "向量化在本机进行，文本与数据库分开存放。"),
    ("采集策略", "新会话记录默认禁止保存全文，允许单项授权。"),
    ("模型切换", "不要替换已指定的语言模型。"),
    ("售后规则", "七天退货需要保留原始包装。"),
    ("归档权限", "共享的内容经作者撤回后立即停止召回。"),
    ("青枫验收", "青枫项目验收代号为海星九号。"),
    ("搜索技术", "项目记忆提供关键词和语义混合检索。"),
    ("客户端接入", "客户端通过 MCP 连接外部记忆服务。"),
    ("长文尾段", "排期的标准材料已完成校验。" * 90 + " 蓝杉演练的最终时间为星期六。"),
]
QUERIES = [
    ("青枫在哪台机器跑", "项目设备"),
    ("怎么更换背景颜色", "系统主题"),
    ("退货需要带什么", "售后规则"),
    ("海星九号", "青枫验收"),
    ("与数据库分开保存什么", "索引方式"),
    ("如何连接外部记忆", "客户端接入"),
    ("回忆一下之前的部署方案", "项目设备"),
    ("mac mini", "项目设备"),
    ("MCP", "客户端接入"),
    ("蓝杉演练是什么时候", "长文尾段"),
]
NEGATIVE = [
    "午饭想吃什么",
    "今天天气怎么样",
    "OK",
    "这是一个全新的需求，帮我想一下",
    "地球到月亮多远？",
]


def rows(total):
    yield from CORPUS
    topics = [
        "花卉浇灌",
        "咖啡研磨",
        "木材保养",
        "玻璃清洗",
        "仓库盘点",
        "钢琴调律",
        "山路徒步",
        "地铁换乘",
        "柑橘采摘",
        "货架整理",
    ]
    for i in range(total - len(CORPUS)):
        topic = topics[i % len(topics)]
        yield (
            f"{topic} {i + 1:04}",
            f"第 {i + 1} 批{topic}样品放在第 {i % 19 + 1} 号区域，登记数量为 {i % 997 + 1} 件。",
        )


def evaluate(home, model, total):
    start = time.perf_counter()
    store = Store(home, Encoder(model))
    loaded = time.perf_counter()
    actor = store.auth(store.issue("sample", "lab", "FakeApp", "write", True))
    for title, body in rows(total):
        store.save(actor, dict(title=title, body=body))
    ready = time.perf_counter()
    timings = []
    results = {}
    for q, title in QUERIES:
        started = time.perf_counter()
        found = store.search(actor, q)
        timings.append((time.perf_counter() - started) * 1000)
        results[q] = {
            "ok": bool(found and found[0]["title"] == title),
            "first": found[0]["title"] if found else None,
            "lexical": found[0]["keyword"] if found else None,
        }
    negatives = [q for q in NEGATIVE if store.context(actor, q)["text"]]
    test = store.context(actor, "蓝杉演练是什么时候")
    has_tail = "星期六" in test["text"]
    return dict(
        items=total,
        dims=store.encoder.dims,
        model=store.encoder.name,
        launch_seconds=round(loaded - start, 2),
        index_seconds=round(ready - loaded, 2),
        search_median_ms=round(statistics.median(timings), 1),
        search_p95_ms=round(sorted(timings)[math.ceil(len(timings) * 0.95) - 1], 1),
        storage_kib=sum(p.stat().st_size for p in home.glob("*.sqlite")) // 1024,
        peak_rss_mib=round(
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            / (2**20 if sys.platform == "darwin" else 1024),
            1,
        ),
        first_correct=sum(r["ok"] for r in results.values()),
        count=len(results),
        queries=results,
        false_automatic=negatives,
        negative_count=len(NEGATIVE),
        context_keeps_relevant_passage=has_tail,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument(
        "--model", type=Path, default=os.getenv("RECALL_MODEL"), required=not os.getenv("RECALL_MODEL")
    )
    p.add_argument("--rows", type=int, default=len(CORPUS))
    p.add_argument("--scratch", type=Path)
    a = p.parse_args()
    if a.rows < len(CORPUS):
        p.error(f"at least {len(CORPUS)} rows")
    with tempfile.TemporaryDirectory(dir=a.scratch, prefix="recall-benchmark-") as tmp:
        print(json.dumps(evaluate(Path(tmp), a.model, a.rows), ensure_ascii=False, indent=2))
