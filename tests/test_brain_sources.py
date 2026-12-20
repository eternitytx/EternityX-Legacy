"""Synthetic grants and real catalog receipts. No provider calls."""
import json
from unittest import TestCase
from unittest.mock import patch

import brain_sources
import catalog_worker
from file_guard import local_scan
import test_private_filing as fixture


class BrainSources(TestCase):
    for name in ("setUp", "who", "proof", "key", "mode", "save", "reply", "capture"):
        locals()[name] = getattr(fixture.PrivateFiling, name)

    def test_all_or_nothing_and_read_revalidation(self):
        self.mode("managed")
        first = self.capture("记住，周报的默认语言为英文。")
        second = self.capture("记住，每次交付前先核对原件。")
        manual = self.save("整理", "资料按月份整理。", self.admin)
        self.assertTrue(catalog_worker.tick(self.store))
        refs = [dict(id=n["id"], revision=n["revision"]) for n in (second, first)]
        with self.store.db(True) as db, local_scan():
            def load(batch=refs, queue=self.queue, provider="astra"):
                before = db.total_changes
                cards = brain_sources.load(db, self.who, queue, batch, provider)
                self.assertEqual(db.total_changes, before)
                return cards

            cards = load()
            self.assertEqual([c["id"] for c in cards], [second["id"], first["id"]])
            self.assertEqual(load(queue=None), cards)
            self.assertEqual(load(provider="flash"), cards)
            for bad in ([], refs * 3, [refs[0]] * 2, [*refs, dict(id=manual["id"], revision=1)],
                        [refs[0], dict(refs[1], revision=2)], [dict(refs[0], revision=True)]):
                self.assertEqual(load(bad), [])
            with patch.object(self.queue, "providers_for", return_value={}):
                self.assertFalse(load())
                self.assertEqual(load(queue=None), cards)
            db.execute("INSERT INTO catalog_exclusions VALUES(?,?,?,1)", (*self.who, first["id"]))
            self.assertFalse(load())
            self.assertFalse(load(queue=None))
            db.execute("DELETE FROM catalog_exclusions")
            routes = json.loads(db.execute("SELECT providers FROM automation_modes").fetchone()[0])
            del routes["astra"]
            db.execute("UPDATE automation_modes SET providers=?", (json.dumps(routes),))
            self.assertFalse(load(queue=None))
            self.assertFalse(load())
            db.execute("UPDATE learn_installations SET paused=1")
            self.assertFalse(load(queue=None, provider="flash"))
        self.call.assert_not_called()
