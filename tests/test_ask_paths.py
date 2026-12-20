"""Two-hop exploration uses only numbered, present, authorized citations."""

import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import agent_ask as ask
import ask_routes
from assist import Assistant
import evolution
from memory import Store
from recall import app_for
from test_store import Stub


QUERY = "云桥服务器上运行哪些服务？"


class AskPaths(unittest.TestCase):
    def setUp(self):
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()), Stub())
        self.owner = self.actor("owner")
        self.key = self.store.issue("owner", "space", "Reader", "read", True)
        self.reader = self.store.auth(self.key)

    def actor(self, name, project="space", private=True):
        return self.store.auth(self.store.issue(name, project, "Lab", "studio", private))

    def note(self, title, body, *related, actor=None, old=None, **options):
        data = dict(title=title, body=body, related=[n["id"] for n in related], **options)
        if old:
            data.update(id=old["id"], revision=old["revision"])
        return self.store.save(actor or self.owner, data)

    def scan(self):
        with self.store.db(True) as db:
            evolution.handle(db, self.owner, dict(op="evolution.scan"))

    def query(self, text=QUERY, *, actor=None, depth="explore", **options):
        p = ask.Request(query=text, depth=depth, **options)
        r = ask.collect(self.store, actor or self.reader, p)
        self.assertEqual(set(r), {"answer", "sources", "steps", "needs_review"})
        self.assertLessEqual(len(r["steps"]), 3)
        self.assertLessEqual(len(r["sources"]), p.limit)
        for i, source in enumerate(r["sources"], 1):
            self.assertIn(f"[{i}]", r["answer"])
            self.assertLessEqual(len(source["excerpt"]), 220)
            self.assertNotIn(source["id"], r["answer"] + "".join(r["steps"]))
        for line in (r["answer"], *r["steps"]):
            for ref in re.findall(r"\[(\d+)\]", line):
                self.assertIn(int(ref), range(1, len(r["sources"]) + 1))
        return r

    def test_forward_reverse_and_mixed_directions_have_no_raw_identifiers(self):
        leaf = self.note("红色幕布", "库位另查")
        middle = self.note("舞台索引", "布景备用", leaf)
        head = self.note("戏台搭建", "先查索引", middle)
        forward = self.query("戏台搭建")
        self.assertIn("[1]→[2]→[3]", forward["answer"])
        self.assertIn("[1]→[2]→[3]", forward["steps"][-1])
        self.assertEqual([s["id"] for s in forward["sources"]], [n["id"] for n in (head, middle, leaf)])
        self.assertTrue(forward["needs_review"])
        self.scan()
        reverse = self.query("红色幕布")
        self.assertIn("[1]←[2]←[3]", reverse["answer"])
        self.note("戏台搭建", "先查索引", old=head)
        self.note("舞台索引", "布景备用", head, leaf, old=middle)
        self.scan()
        self.assertIn("[1]←[2]→[3]", self.query("戏台搭建")["answer"])

    def test_unverified_neighbor_cannot_supply_a_direction_or_another_hop(self):
        tail = self.note("末端", "不可沿未确认的关系抵达")
        lead = self.note("舞台索引", "布景备用", tail)
        unrelated = self.note("无关", "同一扩展中的无关资料")
        head = self.note("戏台搭建", "见舞台索引")
        fake = SimpleNamespace(hints=lambda *_: {}, neighbors=lambda *_: [lead["id"], unrelated["id"]])
        with patch.object(ask_routes, "evolution", fake):
            result = self.query("戏台搭建")
            self.assertEqual([s["id"] for s in result["sources"]], [head["id"], lead["id"]])
            self.assertNotIn("关联路径", str(result))
            self.assertNotIn(tail["id"], str(result))
            self.assertNotIn(unrelated["id"], str(result))

    def test_matching_endpoints_already_filling_the_limit_retain_a_path(self):
        leaf = self.note("戏台搭建后续", "戏台搭建核对座位数。")
        self.note("戏台搭建", "戏台搭建检查地基。", leaf)
        result = self.query("戏台搭建", limit=2)
        self.assertEqual(len(result["sources"]), 2)
        direction = "←" if result["sources"][0]["id"] == leaf["id"] else "→"
        self.assertIn("[1]" + direction + "[2]", result["answer"])

    def test_wrong_inventory_ambiguous_host_and_stale_reverse_edge_do_not_supply_proof(self):
        target = self.note("检索服务", "检索服务部署在云桥服务器。")
        wrong = self.note("部署清单", "北岸服务器服务登记。", target)
        host = self.note("云桥服务器", "北区主机。", wrong)
        self.assertFalse(self.query()["sources"])
        self.note("检索服务", "检索服务部署在云桥服务器。", host, old=target)
        self.scan()
        self.assertIn("[1]←[2]", self.query()["answer"])
        changed = self.note("云桥服务器", "调换机房。", old=host)
        self.assertFalse(self.query()["sources"])
        self.scan()
        self.assertTrue(self.query()["sources"])
        self.note("云桥服务器", "不同的机器。", changed)
        self.assertFalse(self.query()["sources"])

    def test_cycle_depth_limits_and_retracted_target(self):
        far = self.note("不应抵达", "三跳资料")
        tail = self.note("礼堂", "二楼北区", far)
        middle = self.note("节目册", "从大门进场", tail)
        head = self.note("校庆路线", "查看节目册", middle)
        self.note("节目册", "从大门进场", head, tail, old=middle)
        for limit in range(1, 9):
            result = self.query("校庆路线", limit=limit)
            self.assertEqual(len(result["sources"]), min(limit, 3))
            self.assertNotIn(far["id"], str(result))
            self.assertNotIn("三跳资料", str(result))
            if limit == 1:
                self.assertNotIn("关联路径", str(result))
            else:
                self.assertIn("[1]↔[2]" + ("→[3]" if limit >= 3 else ""), result["answer"])
        self.note("礼堂", "封存", old=tail, status="archived")
        self.assertEqual(len(self.query("校庆路线")["sources"]), 2)
        for mode in ("fast", "smart", "deep", "auto"):
            self.assertNotIn("关联路径", str(self.query("校庆路线", depth=mode)))

    def test_two_hop_service_receipt_from_long_text_and_complete_path_budget(self):
        receipt = "归档服务已部署在云桥服务器。"
        target = self.note("归档服务", "清点记录。" * 350 + receipt + "日常巡检。" * 200)
        folder = self.note("服务清单", "云桥服务器的服务登记台账。", target)
        host = self.note("云桥服务器", "北区主机。", folder)
        for limit in (1, 2):
            short = self.query(limit=limit)
            self.assertFalse(short["sources"])
            self.assertNotIn(folder["title"], str(short))
            self.assertNotIn("→", str(short))
        self.store.encoder = None
        out = self.query(limit=3)
        self.assertTrue(out["needs_review"])
        self.assertIn("[1]→[2]→[3]", out["answer"])
        self.assertEqual([s["id"] for s in out["sources"]], [host["id"], folder["id"], target["id"]])
        self.assertEqual(out["sources"][-1]["excerpt"], receipt)
        self.assertNotIn("已上线", out["answer"])

    def test_deployment_is_not_guessed_from_rank_subject_or_plans(self):
        invalid = (
            "拟部署在云桥服务器。", "代理服务已部署在纸桥服务器。", "代理服务计划部署在云桥服务器。",
            "代理服务已部署在云桥服务器。后来已下线。", "代理服务并未部署在云桥服务器。",
            "代理服务已部署在云桥服务器？", "别的服务已部署在云桥服务器。", "昨日聚餐。",
        )
        bad = [self.note("代理服务", body) for body in invalid]
        target = self.note("检索服务", "云桥服务器正在运行检索服务。")
        head = self.note("云桥服务器", "机房记录。", *bad, target)
        output = self.query("请问云桥服务器部署了哪些服务？")
        self.assertEqual([s["id"] for s in output["sources"]], [head["id"], target["id"]])
        self.assertIn("[1]→[2]", output["answer"])
        for n in bad:
            self.assertNotIn(n["id"], str(output))
            self.assertNotIn(n["body"], str(output))

    def test_invisible_directory_never_connects_otherwise_relevant_endpoints(self):
        end = self.note("同步服务", "同步服务已部署在云桥服务器。")
        for i, (body, options) in enumerate((
            ("云桥服务器台账。", dict(status="archived")),
            ("云桥服务器联系人 a@example.invalid。", {}),
            ("云桥服务器台账。有效至 2001-12-01。", {}),
            ("云桥服务器台账。", dict(record=dict(topic="另一个主题"))),
            ("云桥服务器台账。", dict(scope="shared")),
            ("云桥服务器台账。", dict(status="draft")),
        )):
            with self.subTest(example=i):
                directory = self.note("部署索引", body, end, **options)
                head = self.note("云桥服务器", "机房记录。", directory)
                result = self.query()
                self.assertEqual(result["sources"], [])
                self.assertNotIn("部署索引", str(result))
                self.assertNotIn(directory["id"], str(result))
                self.assertNotIn(end["id"], str(result))
                self.assertNotIn("→", str(result))
                self.note("云桥服务器", "停用", old=head, status="archived")

    def test_dossier_requires_current_branch_and_cites_actual_evidence_over_body(self):
        def record(branch, **extra):
            return dict(topic="运维", branch=branch, **extra)

        receipt = "图片服务已运行在云桥服务器上。"
        target = self.note("图片服务", "运维回执。",
                           record=record("prod", evidence=receipt, stage="released"))
        wrong = self.note("同步服务", "同步服务部署在云桥服务器。", record=record("dev"))
        plan = self.note("索引服务", "索引服务部署在云桥服务器。", record=record("prod", stage="proposed"))
        head = self.note("云桥服务器", "线上主机。", wrong, plan, target, record=record("prod"))
        out = self.query(topic="运维", branch="prod")
        self.assertEqual([s["id"] for s in out["sources"]], [head["id"], target["id"]])
        self.assertIn(f"证据「{receipt}」", out["answer"])
        for hidden in (wrong, plan):
            self.assertNotIn(hidden["id"], str(out))
            self.assertNotIn(hidden["title"], str(out))
        self.assertFalse(self.query(actor=self.actor("other"))["sources"])

    def test_http_contract_is_unchanged_and_shared_only_never_gets_private_edges(self):
        target = self.note("同步服务", "同步服务已部署在云桥服务器。")
        self.note("云桥服务器", "机房记录。", target)
        shared = self.note("门禁通道", "入口在南侧。", target, scope="shared")
        peer = self.actor("peer", private=False)
        output = self.query("门禁通道", actor=peer)
        self.assertEqual([s["id"] for s in output["sources"]], [shared["id"]])
        self.assertNotIn("关联路径", str(output))
        with patch.object(Assistant, "config", return_value=None), \
                TestClient(app_for(self.store, 19741, agent_providers={})) as http:
            reply = http.post("/v1/ask", headers={"Authorization": "Bearer " + self.key},
                              json={"query": QUERY, "depth": "explore", "limit": 2})
            self.assertEqual(reply.status_code, 200)
            payload = reply.json()
            self.assertEqual(set(payload), {"answer", "steps", "sources", "needs_review"})
            self.assertEqual(len(payload["steps"]), 3)
            self.assertIn("[1]→[2]", payload["answer"])
        self.assertEqual(self.store.state(self.owner)["calls"], [])
