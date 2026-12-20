"""Offline location-quote smoke benchmark. Run with PYTHONPATH=.:tests."""

from statistics import median
from time import perf_counter

from test_ask_safe import LONG, QUOTE, LocationTests


def run():
    fixture = LocationTests()
    fixture.setUp()
    try:
        with fixture.store.db(True) as db:
            for i in range(100):
                body = LONG if i % 10 == 0 else LONG.replace(QUOTE, "更换滤镜。")
                fixture.store.save(fixture.owner, dict(title=f"场地{i}", body=f"片场{i}。" + body),
                                   transaction=db)
        for mode in ("fast", "deep"):
            samples = []
            for _ in range(21):
                start = perf_counter()
                result = fixture.ask(depth=mode)
                samples.append((perf_counter() - start) * 1000)
                assert [s["excerpt"] for s in result["sources"]] == [QUOTE]
                assert result["needs_review"] and "已省略" in result["answer"]
            warm = sorted(samples[1:])
            print(f"{mode} first={samples[0]:.1f}ms median={median(warm):.1f}ms p95={warm[18]:.1f}ms")
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    run()
