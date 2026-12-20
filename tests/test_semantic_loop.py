"""The existing Store/worker/Studio path, with private synthetic documents only."""
import json
from unittest import TestCase

import agent_models
import agent_tools
import astra_daily
import evolution
import automation_api as api
import learn_store
import semantic_loop
from test_agent_pipeline import USAGE
import test_astra_knowledge as base

PROJECTS = (
    ("青枫平台 · 范围", "青枫平台的目标是减少账单差错。"),
    ("青枫平台 · 核对", "青枫平台已采用双人复核，逐笔核实账单。"),
    ("松林看板 · 范围", "松林看板的目标是核对质检数据。"),
    ("松林看板 · 抽检", "松林看板沿用双人复核，每周保存抽检依据。"),
)
FACTS = (
    ("图册导出 · 初版", "2025-01-01 图册导出格式为SVG。"),
    ("图册导出 · 更新", "2025-01-03 图册导出格式从SVG改为PDF。"),
)
LEAD = (
    ("青枫平台 · 质检", "青枫平台的质检报告必须记录抽检批次。"),
    ("青枫平台 · 导出", "青枫平台的导出界面偏好保留分页预览。"),
)


class Semantic(TestCase):
    for name in ("setUp","who","proof","mode","save","key","capture","view","process","page","seed","drain"):
        locals()[name] = getattr(base.Knowledge, name)

    def reply(self, provider, model, message):
        self.assertEqual((provider,model.model), ("astra",agent_tools.ASTRA))
        data = json.loads(message["text"])
        if isinstance(data,list):
            self.assertEqual(len(data),2)
            self.assertTrue(all(set(row)=={"source","body"} for row in data))
            self.assertTrue(all(row["body"] in dict((*PROJECTS,*FACTS)).values() for row in data))
            choices=message["brain_schema"]["properties"]["choice"]["enum"]
            value = "method" if "method" in choices else "corrects" if "corrects" in choices else "none"
            return agent_models.Reply(dict(choice=value), USAGE, model.model)
        result={}
        for k,row in data.items():
            text = row["paragraphs"][0]
            subject=next(name for name in ("青枫平台","松林看板","图册导出") if name in text)
            role = "纠正" if "改为" in text else "规则" if "图册" in text else "决策"
            if text in dict(LEAD).values():
                role = "偏好" if "偏好" in text else "规则"
            result[k]=dict(domain="软件开发",role=role,period="持续有效",evidence=1,subject=subject)
        return agent_models.Reply(result,USAGE,model.model)

    def load(self, rows=PROJECTS, *, active=True):
        ids=self.seed(rows)
        if active:
            with self.store.db(True) as db:
                astra_daily.configure(db,self.who,self.queue,enabled=True,hour=3)
        self.drain()
        self.store._catalog_queue=self.queue
        return ids

    def decide(self, item, action):
        cmd=api.SemanticReview(op="review_relation",key=item["key"],guard=item["guard"],
                               generation=1,action=action)
        return api.manage(self.queue,self.admin,cmd)

    def projected_links(self):
        with self.store.db() as db:
            db.execute("BEGIN")
            view = evolution.handle(db,self.admin,{"op":"evolution.overview"},queue=self.queue)
            self.assertFalse(db.execute("SELECT 1 FROM evolution_edges WHERE kind LIKE 'semantic_%'").fetchone())
            return [e["status"] for e in view["edges"] if e["kind"]=="semantic_cross"]

    def test_cross_project_review_lookup_and_undo_are_private_and_reversible(self):
        ids=self.load()
        seen = self.page()["semantics"]
        self.assertEqual(seen["counts"].get("cross"),1,seen["counts"])
        self.assertTrue(semantic_loop.batch(self.queue))
        result=self.page()["semantics"]
        self.assertEqual(result["tokens"],180,result)
        self.assertEqual(result["by_lane"]["cross"],dict(compared=1,done=1,pending=1))
        pair,=result["items"]
        self.assertEqual((pair["relation"],pair["verdict"],pair["status"]),("method","method","pending"))
        query="项目关联/青枫平台"
        self.assertFalse(self.store.search(self.writer,query))
        self.assertEqual(self.projected_links(),["inferred"])
        accepted=self.decide(pair,"accept")["items"][0]
        self.assertEqual(self.projected_links(),["confirmed"])
        with self.assertRaises(learn_store.Stale):
            self.decide(pair,"reject")
        self.assertEqual({x["id"] for x in self.store.search(self.writer,query)},{ids[1],ids[3]})
        self.assertFalse(self.store.search(self.other,query))
        self.assertFalse(self.store.search(self.writer,query,branch="unrelated"))
        self.assertEqual(self.decide(accepted,"undo")["items"][0]["status"],"undone")
        self.assertFalse(self.projected_links())
        self.assertFalse(self.store.search(self.writer,query))
        self.queue._astra_indexes.clear()
        self.drain()
        self.assertFalse(semantic_loop.batch(self.queue))
        self.call.assert_called_once()
        self.assertEqual(self.page()["semantics"]["items"][0]["status"],"undone")
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM project_records").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM revisions").fetchone()[0],4)
            for table in ("astra_semantic_jobs","astra_semantic_reviews"):
                self.assertNotIn("复核",repr(list(map(tuple,db.execute("SELECT * FROM "+table)))))

    def test_new_fact_query_follows_live_evidence_and_no_opt_in_is_local(self):
        ids=self.load(FACTS,active=False)
        chain,=self.page()["evolution"]["facts"]
        self.assertEqual(chain["current"]["id"],ids[1])
        query="事实演化/"+chain["subject"]+"/"+chain["attribute"]
        self.assertEqual({n["id"] for n in self.store.search(self.writer,query)},set(ids))
        self.assertFalse(self.store.search(self.other,query))
        self.assertFalse(semantic_loop.batch(self.queue))
        self.call.assert_not_called()
        api.manage(self.queue,self.admin,api.CatalogChange(op="catalog_exclude",note=ids[1],revision=1,generation=1))
        self.assertFalse(self.store.search(self.writer,query))

    def test_project_lead_needs_user_choice_and_both_witnesses(self):
        ids = self.load(LEAD, active=False)
        page = self.page()
        self.assertFalse(page["profiles"])
        pair, = page["semantics"]["items"]
        self.assertEqual((pair["relation"], pair["status"]), ("cluster","pending"))
        query = "项目档案/青枫平台"
        self.assertFalse(self.store.search(self.writer,query))
        accepted, = self.decide(pair,"accept")["items"]
        self.assertEqual({r["id"] for r in self.store.search(self.writer,query)},set(ids))
        api.manage(self.queue,self.admin,api.CatalogChange(op="catalog_exclude",note=ids[1],revision=1,generation=1))
        self.assertFalse(self.store.search(self.writer,query))
        with self.assertRaises(learn_store.Stale):
            self.decide(accepted,"undo")
        self.call.assert_not_called()

    def test_permission_revocation_during_dispatch_invalidates_late_answer(self):
        self.load()
        def revoke(*args):
            with self.store.db(True) as db:
                astra_daily.configure(db,self.who,self.queue,enabled=False,hour=3)
            return self.reply(*args)
        self.call.side_effect=revoke
        self.assertTrue(semantic_loop.batch(self.queue))
        result=self.page()["semantics"]
        self.assertEqual(result["tokens"],180)
        self.assertEqual(result["items"][0]["verdict"],"")
        self.assertEqual(result["items"][0]["model"],"stale")

    def test_failed_or_different_model_is_not_replayed_or_promoted(self):
        self.load()
        self.call.side_effect=lambda *_: agent_models.Reply({"choice":"method"},USAGE,"unexpected")
        self.assertTrue(semantic_loop.batch(self.queue))
        self.assertFalse(semantic_loop.batch(self.queue))
        item=self.page()["semantics"]["items"][0]
        self.assertEqual((item["model"],item["reason"],item["verdict"]),("failed","mismatch",""))
        self.call.assert_called_once()
