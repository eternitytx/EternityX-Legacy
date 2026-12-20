import json
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import preview
from mac import recovery


class Recovery(unittest.TestCase):
    def test_pause_survives_checks_until_explicit_start(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root, run = home / "Recall", home / "Recall/run"
        data = root / "data"
        data.mkdir(parents=True, mode=0o700)
        root.chmod(0o700)
        (data / "recall.sqlite").touch()
        self.enterContext(patch.multiple(preview, ROOT=root, RUN=run, DATA=data, PID=run / "pid"))
        preview.server_action("stop")
        self.assertEqual(preview.server_action("ensure"), {"paused": True})
        self.assertTrue((run / "paused").exists())
        info = {"pid": 100, "release": preview.BASE.name}
        preview.PID.write_text(json.dumps(info))
        self.enterContext(patch("preview.owns", return_value=True))
        self.enterContext(patch("preview.verified"))
        self.enterContext(patch("local_keys.identity", return_value=("A", "P")))
        self.assertEqual(preview.server_action("start"), info)
        self.assertFalse((run / "paused").exists())
        self.assertEqual(preview.server_action("ensure"), info)

    def test_scoped_registration_and_safe_removal(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        target = home / f"Library/LaunchAgents/{recovery.LABEL}.plist"
        with patch("mac.recovery.subprocess.run") as run:
            run.return_value.returncode = 1
            recovery.manage("install", home)
            job = plistlib.loads(target.read_bytes())
            self.assertEqual(
                job["ProgramArguments"],
                [str(home / "Library/Application Support/Recall Beta/Recall/current/mac/service"), "ensure"],
            )
            self.assertEqual(job["StartInterval"], 60)
            self.assertEqual(job["ProcessType"], "Standard")
            self.assertEqual(run.call_args.args[0][1], "bootstrap")
            run.return_value.returncode = 0
            recovery.manage("remove", home)
            self.assertFalse(target.exists())
            self.assertEqual(run.call_args.args[0][1], "bootout")
            target.write_bytes(b"other")
            with self.assertRaises(ValueError):
                recovery.manage("remove", home)
            self.assertEqual(target.read_bytes(), b"other")
