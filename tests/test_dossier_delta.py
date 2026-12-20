import copy
import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import dossier
import dossier_delta as delta
import dossier_export as archive
from dossier_restore import restore
from memory import Store
from test_store import Stub


class DeltaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.base = self.root / "base"
        self.target = self.root / "target"
        self.diff = self.root / "diff"
        self.out = self.root / "rebuilt"
        self.store = Store(self.root / "library", Stub())
        self.actor = self.store.auth(self.store.issue("A", "demo", "Studio", "studio", True))
        self.config = self.root / "config"
        self.key = self.store.issue("A", "demo", "Reader", "read", True)
        self.config.write_text(json.dumps({"token": self.key}))
        self.config.chmod(0o600)
        self.stable = self.save("保持原样")
        self.old = self.save("修改前")
        self.gone = self.save("归档正文")
        first = self.export(self.base)
        self.save("归档正文", self.gone, status="archived")
        self.save("修改后", self.old, record=dict(
            topic="青枫", stage="tested", evidence="run-12", certainty="confirmed"))
        self.save("新增")
        second = self.export(self.target)
        self.pins = dict(base_sha256=first, target_sha256=second, project="demo", owner="A")

    def save(self, body, prior=None, **fields):
        payload = dict(title="青枫", body=body, record={"topic": "青枫"})
        if prior:
            payload.update(id=prior["id"], revision=prior["revision"])
        return self.store.save(self.actor, payload | fields)

    def export(self, path):
        return archive.export(self.store.root, self.config, path)["manifest_sha256"]

    def create(self):
        return delta.create(self.base, self.target, self.diff, **self.pins)

    def rebuild(self):
        return delta.rebuild(self.base, self.diff, self.out, **self.pins)

    def cli(self, mode, source, out):
        cmd = [sys.executable, "-B", str(Path(delta.__file__).resolve()), mode,
               self.base, source, "--out", out]
        for key, value in self.pins.items():
            cmd.extend(["--" + key.replace("_", "-"), value])
        return json.loads(subprocess.check_output(cmd))

    def test_cli_round_trip(self):
        info = self.cli("create", self.target, self.diff)
        self.assertEqual((info["upsert"], info["remove"], info["count"]), (2, 1, 3))
        text = (self.diff / "delta.json").read_text()
        self.assertEqual(json.loads(text)["remove"], [self.gone["id"]])
        for value in ("归档正文", "修改前", "保持原样", self.key, self.stable["id"]):
            self.assertNotIn(value, text)
        self.assertEqual(info, self.cli("rebuild", self.diff, self.out))
        pin = self.pins["target_sha256"]
        self.assertEqual(archive.verify(self.out, pin)["count"], 3)
        for file in self.target.iterdir():
            self.assertEqual(file.read_bytes(), (self.out / file.name).read_bytes())
        trial = self.root / "trial"
        result = restore(self.out, trial, sha256=pin, project="demo", owner="A")
        self.assertEqual(result["downgraded"], 1)
        store = Store(trial, Stub())
        with self.assertRaises(PermissionError):
            store.auth(self.key)
        actual = dossier.current(store, self.actor)["items"]
        expected = json.loads((self.target / "dossier.json").read_bytes())["items"]
        for item in expected:
            item.update(related=[], origin="")
            item["record"]["certainty"] = "reported"
        self.assertEqual(actual, expected)

    def test_empty(self):
        self.target = self.base
        self.pins["target_sha256"] = self.pins["base_sha256"]
        self.create()
        info = self.rebuild()
        self.assertEqual((info["upsert"], info["remove"]), (0, 0))
        archive.verify(self.out, self.pins["base_sha256"])

    def test_pins_identity_and_rollback(self):
        self.create()
        for key, value in (("project", "other"), ("owner", "B"), ("base_sha256", "0"*64),
                           ("target_sha256", "0"*64), ("target_sha256", None)):
            with self.subTest(key=key), patch.dict(self.pins, {key: value}):
                with self.assertRaises(ValueError):
                    self.rebuild()
                with self.assertRaises(ValueError):
                    delta.create(self.base, self.target, self.out, **self.pins)
        with self.assertRaises(ValueError):
            delta.rebuild(self.target, self.diff, self.out, **self.pins)
        reverse = dict(self.pins, base_sha256=self.pins["target_sha256"],
                       target_sha256=self.pins["base_sha256"])
        with self.assertRaises(ValueError):
            delta.create(self.target, self.base, self.out, **reverse)
        self.assertFalse(self.out.exists())

    def test_tampering(self):
        self.create()
        path = self.diff / "delta.json"
        original = json.loads(path.read_bytes())
        stable = next(i for i in json.loads((self.base / "dossier.json").read_bytes())["items"]
                      if i["id"] == self.stable["id"])
        for mutate in (
            lambda d: d.update(format="recall-dossier-delta/2"),
            lambda d: d.update(owner="B"),
            lambda d: d.update(remove=[]),
            lambda d: d.update(remove=["../danger"]),
            lambda d: d.update(token="unexpected"),
            lambda d: d["upsert"].append(stable),
            lambda d: d["upsert"].append(d["upsert"][0]),
            lambda d: d["upsert"][0].update(body="篡改"),
            lambda d: d["upsert"][0].update(scope="shared"),
            lambda d: d["upsert"][0].update(id="../bad"),
            lambda d: next(i for i in d["upsert"] if i["id"] == self.old["id"]).update(revision=1),
        ):
            doc = copy.deepcopy(original)
            mutate(doc)
            path.write_bytes(archive._json(doc))
            with self.assertRaises(ValueError):
                self.rebuild()
            self.assertFalse(self.out.exists())
        path.write_bytes(archive._json(original) + b" ")
        with self.assertRaises(ValueError):
            self.rebuild()
        path.write_bytes(archive._json(original))
        (self.diff / "extra").touch()
        with self.assertRaises(ValueError):
            self.rebuild()

    def test_existing_and_links(self):
        self.create()
        self.out.mkdir()
        with self.assertRaises(OSError):
            self.rebuild()
        self.assertEqual(list(self.out.iterdir()), [])
        self.out.rmdir()
        self.out.symlink_to(self.store.root)
        with self.assertRaises(OSError):
            self.rebuild()
        self.assertTrue(self.out.is_symlink())
        self.out.unlink()
        with self.assertRaises(PermissionError):
            delta.rebuild(self.base, self.diff, self.store.root / "nested", **self.pins)
        with self.assertRaises(PermissionError):
            delta.rebuild(self.base, self.diff, self.diff / "nested", **self.pins)
        for file in (self.diff / "delta.json", self.base / "manifest.json"):
            outside = self.root / file.name
            file.rename(outside)
            file.symlink_to(outside)
            with self.assertRaises((OSError, ValueError)):
                self.rebuild()
            file.unlink()
            outside.rename(file)
        self.assertFalse(self.out.exists())

    def test_concurrent_publish(self):
        self.create()
        gate = Barrier(2, timeout=10)
        publish = delta._publish

        def simultaneous(*args):
            gate.wait()
            return publish(*args)

        def worker(_):
            try:
                self.rebuild()
                return True
            except FileExistsError:
                return False

        with patch.object(delta, "_publish", simultaneous), ThreadPoolExecutor(2) as workers:
            self.assertEqual(sorted(workers.map(worker, range(2))), [False, True])
        archive.verify(self.out, self.pins["target_sha256"])
        self.assertFalse(list(self.root.glob(".dossier-*")))

    def test_interrupted(self):
        with patch.object(delta, "_publish", side_effect=OSError), self.assertRaises(OSError):
            self.create()
        self.assertFalse(self.diff.exists())
        self.create()
        with patch.object(delta, "_load_fd", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.rebuild()
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.root.glob(".dossier-*")))
        self.rebuild()

    def test_resealed_revision_conflict(self):
        # Even a structurally valid, separately pinned target cannot rewrite a revision.
        data = json.loads((self.target / "dossier.json").read_bytes())
        changed = next(item for item in data["items"] if item["id"] == self.old["id"])
        changed["revision"] = 1
        hashes = {}
        for name, content in archive._files(data):
            (self.target / name).write_bytes(content)
            hashes[name] = archive._digest(content)
        manifest = archive._manifest(hashes)
        (self.target / "manifest.json").write_bytes(manifest)
        self.pins["target_sha256"] = archive._digest(manifest)
        archive.verify(self.target, self.pins["target_sha256"])
        with self.assertRaises(ValueError):
            self.create()
        self.assertFalse(self.diff.exists())

    def test_remove_everything(self):
        for item in dossier.current(self.store, self.actor)["items"]:
            self.save(item["body"], item, status="archived")
        self.target = self.root / "empty"
        self.pins["target_sha256"] = self.export(self.target)
        info = self.create()
        self.assertEqual((info["upsert"], info["remove"]), (0, 3))
        self.assertEqual(self.rebuild()["count"], 0)
        archive.verify(self.out, self.pins["target_sha256"])

    def test_tampered_snapshot_and_forged_destination(self):
        self.create()
        path = self.diff / "delta.json"
        doc = json.loads(path.read_bytes())
        doc["target_sha256"] = self.pins["base_sha256"]
        path.write_bytes(archive._json(doc))
        with self.assertRaises(ValueError):
            self.rebuild()
        with patch.dict(self.pins, target_sha256=self.pins["base_sha256"]), self.assertRaises(ValueError):
            self.rebuild()
        (self.target / "dossier.json").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            delta.create(self.base, self.target, self.out, **self.pins)
        self.assertFalse(self.out.exists())
