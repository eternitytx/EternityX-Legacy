import sqlite3
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import catalog_view


class CatalogView(unittest.TestCase):
    def test_private_candidates_are_paged_before_live_resolution(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE members(project,user);
            INSERT INTO members VALUES ('p','me');
            CREATE TABLE automation_modes(project,owner,mode,generation);
            INSERT INTO automation_modes VALUES ('p','me','local',1);
            CREATE TABLE catalog_entries(project,owner,note,revision,event,generation,bucket,topic,reason,updated);
            CREATE TABLE catalog_exclusions(project,owner,note,revision);
            CREATE TABLE memory_events(id,project,owner,note,revision,source,client,source_event,status,scope);
            CREATE TABLE notes(id,project,owner,revision,status,scope);
            INSERT INTO catalog_exclusions VALUES ('p','me','hidden',1),('p','me','ok',0);
        """)
        for n, name in enumerate(("hidden", "ok", "stale", "blocked", "other")):
            owner = "other" if name == "other" else "me"
            db.execute("INSERT INTO catalog_entries VALUES ('p',?,?,1,?,1,'project','旧文字','旧理由',?)",
                       (owner, name, name, n))
            db.execute("INSERT INTO memory_events VALUES (?,'p',?,?,1,'writer','','','active','private')",
                       (name, owner, name))
            db.execute("INSERT INTO notes VALUES (?,'p',?,?,'active','private')",
                       (name, owner, 2 if name == "stale" else 1))

        def resolve(db, who, event, hints):
            self.assertIn(event["note"], ("ok", "hidden", "blocked"))
            if event["note"] != "blocked":
                return dict(bucket="project", topic="海湾", reason="本人确认")

        with patch.dict(sys.modules, auto_catalog=SimpleNamespace(resolve=resolve)), \
                patch.object(catalog_view.managed_evidence, "weights", return_value={}):
            def page(**kw):
                return catalog_view.page(db, ("p", "me"), **kw)
            self.assertEqual(page(limit=2), dict(items=[], more=True, offset=0))
            item = dict(id="ok", revision=1, bucket="project", topic="海湾", reason="本人确认",
                        updated=1, excluded=False)
            self.assertEqual(page(bucket="project", offset=2), dict(items=[item], more=False, offset=2))
            self.assertEqual(page(bucket="excluded")["items"], [dict(item, id="hidden", updated=0, excluded=True)])
            db.execute("UPDATE automation_modes SET mode='paused'")
            self.assertFalse(page()["items"])
