"""Per-request counters for the existing local-answer steps. No queries, IDs or DB writes."""

from collections import Counter
from dataclasses import dataclass, field
from time import perf_counter_ns


_MODES = {"fast": "极速", "smart": "智能", "deep": "深度", "explore": "探索"}
_ROUTES = ("词法与证据检索", "词法、证据与本地向量检索", "原问和关键词双路向量检索")
_FILTERS = {
    "condition": "条件不符", "coverage": "匹配不足", "evidence": "引文不支持",
    "protected": "引用受限",
}


@dataclass
class Trace:
    """Count only inspections of authorized rows, including any separate link checks."""

    started: int = field(default_factory=perf_counter_ns)
    times: list = field(default_factory=list)
    rejected: Counter = field(default_factory=Counter)
    checked: int = 0
    linked: int = 0
    paths: list[str] = field(default_factory=list)
    search_time: str = ""
    vectors: int = 0
    stopped: bool = False
    duplicates: int = 0

    def checkpoint(self):
        now = perf_counter_ns()
        elapsed = now - (self.times[-1] if self.times else self.started)
        self.times.append(now)
        return f"{elapsed / 1_000_000:.1f} ms"

    def routing(self, p, mode, width):
        name = ("自动选择" if p.depth == "auto" else "") + _MODES[mode]
        scope = "指定主题和分支" if p.branch else "指定主题" if p.topic else "当前授权空间"
        return f"{scope} · {name} · {width} 个检索词 · 最多 {p.limit} 条 · {self.checkpoint()}"

    def finish(self, result, selected=(), *, reason=""):
        steps = result["steps"]
        checks = self.checked + self.linked
        filtered = sum(self.rejected.values())
        passed = checks - filtered
        route = _ROUTES[self.vectors]
        if self.stopped:
            route += "，遇到分歧提前停止"
        filters = "、".join(f"{label} {self.rejected[key]}" for key, label in _FILTERS.items()
                           if self.rejected[key])
        count = f"共核对 {checks} 次，排除 {filtered} 次"
        if filters:
            count += f"（{filters}）"
        count += f"，通过 {passed} 次"
        if not checks:
            count += "，当前范围没有候选"
        steps.append(f"{route} · {self.search_time}\n{count}")
        kept = len(selected)
        weak = sum(h.weak for h in selected)
        excluded = passed - kept
        selection = f"未选 {excluded} 条"
        if self.duplicates:
            selection += f"（含重复 {self.duplicates} 条）"
        if reason:
            selection += f" · {reason}"
        elif excluded > self.duplicates:
            selection += " · 按主题、依据强度和条数上限取舍"
        out = f"返回 {kept} 条（直接依据 {kept - weak}，待核对线索 {weak}）"
        links = ""
        if self.paths:
            hops = max(path.count("[") - 1 for path in self.paths)
            links = f"关联 {hops} 跳，" + (f"共核对 {self.linked} 次，" if self.linked else "")
        steps.append(f"{links}核对阶段并摘录原文 · {self.checkpoint()}\n{selection}，{out}")
        if self.paths:
            # Optional consultation may replace the answer but preserves this trace.
            steps[-1] += "\n显式关联路径 " + "、".join(self.paths)
        return result
