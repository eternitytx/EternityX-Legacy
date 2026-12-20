"""Isolated acceptance using a real local encoder and no model service or real identities.

Run .runtime/bin/python -B tests/blueprint_offline.py --model <local GGUF>.
All timings are in-process HTTP with synthetic credentials, not a physical host SLA.
"""

import argparse
import json
import os
from pathlib import Path
import socket
from statistics import median
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assist import Assistant
from memory import Encoder, Store
from recall import app_for
from snapshots import backup, restore

STAGES = ("proposed", "decided", "implemented", "tested", "released", "accepted")


def exercise(root, model):
    encoder = Encoder(model)
    db = Store(root / "data", encoder)
    author = db.issue("owner", "space", "Studio", "studio", True)
    second = db.issue("owner", "space", "Reader", "read", True)
    other = db.issue("peer", "space", "Other", "read", True)
    timings = []
    expected = {}

    def auth(token):
        return {"Authorization": "Bearer " + token}

    with TestClient(app_for(db, 19741, agent_providers={})) as web:
        assert web.get("/health").json()["dimensions"] == encoder.dims
        for stage in STAGES:
            for certainty in ("reported", "confirmed"):
                title = "海蓝验收" + stage + certainty
                out = dict(
                    title=title, kind="event", body=f"{title} 的材料已核对",
                    record=dict(topic="海蓝", branch="verify", stage=stage, certainty=certainty,
                                evidence="隔离样本 " + title),
                )
                start = perf_counter()
                created = web.post("/v1/memories", headers=auth(author), json=out)
                assert created.status_code == 200
                uid = created.json()["id"]
                expected[uid] = out["record"]
                search = web.post("/v1/search", headers=auth(second), json={"query": title, "limit": 5})
                assert search.status_code == 200
                assert uid in {item["id"] for item in search.json()["items"]}
                timings.append((perf_counter() - start) * 1000)
        assert web.get("/v1/dossier", headers=auth(other)).json()["items"] == []
        rows = web.get("/v1/dossier", headers=auth(second)).json()["items"]
        assert {row["id"]: row["record"] for row in rows} == expected
    backup(db, root / "snapshot")
    start = perf_counter()
    restore(root / "snapshot", root / "recovered", encoder)
    recovered = Store(root / "recovered", encoder)
    recovered.reindex(force=True)
    restore_ms = (perf_counter() - start) * 1000
    with recovered.db() as conn:
        for schema in ("main", "indexdb"):
            assert conn.execute(f"PRAGMA {schema}.integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0] == 0
        for table in ("notes", "revisions", "keywords", "indexdb.vectors"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == len(expected)
    fresh = recovered.issue("owner", "space", "Recovered", "read", True)
    with TestClient(app_for(recovered, 19741, agent_providers={})) as web:
        assert web.get("/v1/dossier", headers=auth(second)).status_code == 403
        rows = web.get("/v1/dossier", headers=auth(fresh)).json()["items"]
        assert {r["id"]: r["record"] for r in rows} == expected
        for row in rows:
            response = web.post("/v1/search", headers=auth(fresh), json={"query": row["title"], "limit": 5})
            assert row["id"] in {hit["id"] for hit in response.json()["items"]}
    assert max(timings) < 30_000
    return dict(
        dims=encoder.dims, records=len(expected), median_ms=round(median(timings), 2),
        max_ms=round(max(timings), 2), restore_and_reindex_ms=round(restore_ms, 2),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Enable Python assertions for this acceptance run.")
    network = AssertionError("Unexpected network access")
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "RECALL_HOME": home}, clear=True),
        patch.object(Assistant, "config", return_value=None),
        patch.object(socket.socket, "connect", side_effect=network) as connect,
        patch.object(socket, "getaddrinfo", side_effect=network) as lookup,
    ):
        result = exercise(Path(home), args.model)
        connect.assert_not_called()
        lookup.assert_not_called()
        print(json.dumps(result))
