"""Paired microbenchmark from the repository root, using only a synthetic local store.

export TMPDIR=$(mktemp -d "$HOME/Downloads/Cache/Recall-tools/agent.XXXXXX")
git show b70c772:agent_tools.py > "$TMPDIR/agent_before.py"
env -i PATH="$PATH" HOME="$TMPDIR" TMPDIR="$TMPDIR" PYTHONPATH=".:$TMPDIR" \
  .runtime/bin/python -B tests/benchmark_agent_lookup.py
"""

import math
import statistics
import tempfile
import time

import agent_before
import agent_tools
from memory import Store
from test_agent_lookup import Encoder, record


def fixture(store):
    owner = store.auth(store.issue("a", "space", "Studio", "studio", True))
    identity = ("space", "a")
    with store.db(True) as db:
        def save(title, body, **kwargs):
            return store.save(owner, dict(title=title, body=body, **kwargs), transaction=db)

        for i in range(3000):
            meta = record(topic=f"干扰{i % 100}") if i % 2 else None
            save(f"库存检查 {i}", f"2026-12-16 货架盘点 {i} " + "明细" * 60, record=meta)
        original = save("偏好", "使用圆角按钮")
        related = save("颜色方案", "按钮配色采用灰蓝")
        proof = save("历史凭单", "结束", record=record("run-42"))
        cases = [
            ("duplicate", save("约定", original["body"], status="draft"), original),
            ("lexical", save("外观", "按钮配色待核验", status="draft"), related),
            ("evidence", save("待查", "核实", record=record("run-42"), status="draft"), proof),
            ("date", save("消息排查", "2026-12-16 客户回访", status="draft"), None),
        ]
        return [(name, agent_tools.load(db, identity, [agent_tools.ref(src)]),
                 agent_tools.ref(target) if target else None) for name, src, target in cases]


def run(store, cases):
    for name, notes, expected in cases:
        engines = [agent_before, agent_tools]
        times = {tool: [] for tool in engines}
        for i in range(21):
            engines.reverse()
            for tool in engines:
                start = time.perf_counter_ns()
                result = tool.check(store, ("space", "a"), notes, [], lambda: True)
                elapsed = (time.perf_counter_ns() - start) / 1e6
                if i:
                    times[tool].append(elapsed)
                if tool is agent_tools:
                    assert [f["target"] for f in result["findings"]] == ([expected] if expected else [])
        for tool, values in times.items():
            print(name, tool.__name__, "median_ms", round(statistics.median(values), 3),
                  "p95_ms", round(sorted(values)[math.ceil(.95 * len(values)) - 1], 3))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        store = Store(root, Encoder())
        run(store, fixture(store))
