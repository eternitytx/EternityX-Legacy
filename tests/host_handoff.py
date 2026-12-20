"""Shared synthetic selector for tests/integration.py --handoff only."""

QUERY = dict(topic="桦木交接", branch="feature/lab", focus="演练核验", limit=1, budget=512)


def verify(result):
    assert result["version"] == 1 and result["release"] == "unknown"
    assert len(result["text"]) <= QUERY["budget"]
    assert len(result["items"]) == 1
    row = result["items"][0]
    assert row["stage"] == "tested" and row["certainty"] == "reported"
    assert row["evidence"] == QUERY["focus"]
    print("Explicit private handoff OK")
