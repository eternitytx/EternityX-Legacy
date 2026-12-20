"""Run with python3 -I -B -S tests/learning_accuracy.py (synthetic data only)."""

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

if __name__ == "__main__":
    tests = Path(__file__).resolve().parent
    sys.path[:0] = [str(tests.parent), str(tests)]

from adapters.recall.learning import analyze, eligible_turn, extract, extract_assistant, permitted_turn
from learning_cases import CASES
from learning_conversational_cases import CASES as CONVERSATIONAL


def observe(group, expected, text):
    if expected == "veto":
        claim = "我确认星野项目的代号为风谷。"
        result = "星野项目已完成测试。"
        for user in (text + "。" + claim, claim + text):
            if permitted_turn(user) or eligible_turn(user) or extract(user, result):
                return "exposed", ""
        if analyze("user", text) or extract_assistant(text + "。" + result):
            return "exposed", ""
        return "", ""
    if group.endswith("-assistant"):
        rows = extract("请继续开发星野项目。", text)
        if rows != extract_assistant(text):
            return "inconsistent", ""
        origin = "assistant"
    else:
        rows = extract(text)
        origin = "user"
    item = analyze(origin, text)
    if not item and not rows:
        return "", ""
    if not item or rows != [{"origin": origin, "snippet": text}]:
        return "inconsistent", ""
    return item["op"], item["kind"]


def evaluate(cases):
    groups = defaultdict(Counter)
    failures = []
    seen = set()
    for group, expected, kind, examples in cases:
        for text in examples:
            if text in seen:
                raise ValueError("Duplicate synthetic example")
            seen.add(text)
            group_total = groups[group]
            group_total["total"] += 1
            observed, actual_kind = observe(group, expected, text)
            op = "" if expected == "veto" else expected
            key = ("tp" if observed else "fn") if op else ("fp" if observed else "tn")
            group_total[key] += 1
            if op == observed and kind == actual_kind:
                group_total["exact"] += 1
            else:
                failures.append({
                    "id": group + "-" + str(group_total["total"]).zfill(2),
                    "expected": [expected, kind], "actual": [observed, actual_kind],
                })
    counts = sum(groups.values(), Counter())
    tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
    return {
        "counts": {key: counts[key] for key in ("total", "tp", "fp", "tn", "fn", "exact")},
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn),
        "groups": dict(groups),
        "failures": failures,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("primary", "conversational", "all"), default="primary")
    suites = {"primary": CASES, "conversational": CONVERSATIONAL, "all": CASES + CONVERSATIONAL}
    report = evaluate(suites[parser.parse_args().suite])
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(bool(report["failures"]))
