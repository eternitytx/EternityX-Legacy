"""Offline paired retrieval experiment. See docs/handoff.md for the baseline module."""

from collections import defaultdict
import json
import math
import random
import sqlite3
import statistics
import tempfile
import time

import handoff
import handoff_before
from memory import Store


SEED = 421103
ROUNDS = 40
ACTOR = dict(project="demo", user="a", access="read", private=True)


def task_text(i):
    # Written cue and query are deliberately different for three of four groups.
    code = 100000 + i
    word = ("排班冲突", "同步超时", "图表错位", "账单导出", "消息撤回",
            "设备离线", "队列拥塞", "缓存失效", "通知重复", "归档恢复")[i // 4]
    return (
        (f"run-{code}", f"run-{code}"),
        (f"run-{code}", f"ＲＵＮ-{code}"),
        (word, word[:2] + " " + word[2:]),
        (f"校验通过 {code}", f"{code} 校验通过"),
    )[i % 4]


def corpus(db, rng):
    # Labels are assigned before insertion, independently of either ranker.
    # Every cue also appears in other branches and unrelated release statements.
    labels = {}
    slots = rng.sample(range(1000), ROUNDS)
    fields = ("evidence", "title", "body")
    for i in range(ROUNDS):
        labels[slots[i]] = (i, fields[i % 3])
        labels[1000 + i * 10 + rng.randrange(10)] = (i, fields[(i + 1) % 3])
    truth = {}
    for i in range(10000):
        uid = f"{i:032x}"
        updated = f"2026-01-01T00:00:{i // 200:02d}.000Z"
        topic = "集中" if i < 1000 else f"分组{(i - 1000) // 10}"
        branch = "dev"
        stage = "tested"
        title = f"回归检查 {i}"
        body = "样例数据，检查状态与日志。" * 18
        evidence = f"run-{100000 + i}0"
        if i in labels:
            task, field = labels[i]
            cue = task_text(task)[0]
            truth[topic, task] = (uid, field)
            if field == "body":
                body += cue
            elif field == "title":
                title += " " + cue
            else:
                evidence = cue
        if i >= 1400:
            stage = "released"
            evidence = task_text(i % ROUNDS)[0] + " 过期线索"
            if i < 2400:
                topic, branch = "集中", "main"
        meta = dict(topic=topic, branch=branch, stage=stage, certainty="reported", evidence=evidence)
        note = dict(id=uid, project="demo", owner="a", client="Fixture", title=title, body=body,
                    kind="event", scope="private", status="active", related="[]", revision=1,
                    created=updated, updated=updated, idem=None, origin="")
        db.execute("INSERT INTO notes VALUES (" + ",".join(":" + k for k in note) + ")", note)
        db.execute("INSERT INTO revisions VALUES(?,1,?,?)", (uid, json.dumps(note), "Fixture"))
        db.execute("INSERT INTO project_records VALUES(?,1,?)", (uid, json.dumps(meta)))
    return truth


def cases(rng):
    queries = []
    for i in range(ROUNDS):
        cue = task_text(i)[1]
        for scenario, topic, focus in (
            ("small", f"分组{i}", cue),
            ("dense", "集中", cue),
            ("summary", "集中", ""),
            ("negative", "集中", "过期线索" if i % 2 else f"run-{200000 + i}"),
        ):
            request = handoff.Request(topic=topic, branch="dev", focus=focus,
                                      budget=(512, 1800, 6000)[i % 3])
            queries.append((scenario, i, request))
    rng.shuffle(queries)
    return queries


def measure(store, truth, queries):
    versions = {"before": handoff_before.collect, "after": handoff.collect}
    samples = defaultdict(list)
    scores = defaultdict(int)
    for fn in versions.values():
        for _, _, req in queries[:4]:
            fn(store, ACTOR, req)
    for index, (scenario, task, req) in enumerate(queries):
        results = []
        for version in (list(versions) if index % 2 else list(reversed(versions))):
            start = time.perf_counter_ns()
            result = versions[version](store, ACTOR, req)
            samples[scenario, version].append((time.perf_counter_ns() - start) / 1e6)
            results.append(result)
            assert len(result["text"]) <= req.budget and result["release"] == "unknown"
            items = result["items"]
            if scenario == "negative":
                correct = not items and result["omitted"] == 0
            elif scenario == "summary":
                correct = len(items) == 1 and items[0]["id"] == f"{999:032x}"
            else:
                correct = bool(items) and (items[0]["id"], items[0]["reason"]) == truth[req.topic, task]
            scores[scenario, version] += int(correct)
        assert results[0] == results[1], (scenario, task)
    print("scenario version median_ms p95_ms correct")
    for key, values in sorted(samples.items()):
        p95 = sorted(values)[math.ceil(.95 * len(values)) - 1]
        print(*key, round(statistics.median(values), 3), round(p95, 3), f"{scores[key]}/{len(values)}")
    print("identical responses", len(queries))
    assert sum(scores.values()) == 2 * len(queries)


if __name__ == "__main__":
    print("SQLite", sqlite3.sqlite_version, "seed", SEED)
    rng = random.Random(SEED)
    with tempfile.TemporaryDirectory() as root:
        store = Store(root, None)
        with store.db(True) as db:
            truth = corpus(db, rng)
        measure(store, truth, cases(rng))
