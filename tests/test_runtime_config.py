"""Configuration tests never access existing operator profiles or cloud services."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import history_redaction
import runtime_config as cfg


class ProfileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), clear=True))

    def test_default_is_separate_and_first_owner_is_stable(self):
        self.assertEqual(cfg.profile(), self.home / "Library/Application Support/Recall Beta")
        self.assertEqual(cfg.prepare("alice", "Lab"), ("alice", "Lab"))
        self.assertEqual(cfg.prepare("bob", "Other"), ("alice", "Lab"))
        self.assertFalse((self.home / "Recall").exists())
        self.assertTrue(Path(os.environ["RECALL_FILE_GUARD"]).is_relative_to(cfg.profile()))
        os.environ["RECALL_PROFILE"] = str(self.home / "new")
        self.assertEqual(cfg.prepare("bob", "Other"), ("bob", "Other"))

    def test_reject_unsafe_paths_and_identity(self):
        for invalid in ("relative", "/tmp/../other"):
            os.environ["RECALL_PROFILE"] = invalid
            with self.assertRaises(ValueError):
                cfg.profile()
        os.environ["RECALL_PROFILE"] = str(self.home / "empty")
        with self.assertRaises(ValueError):
            cfg.prepare(" ", "Lab")

    def test_explicit_model_routes(self):
        default = "https://example.invalid/chat"
        os.environ.update(RECALL_FLASH_URL="", RECALL_FLASH_MODEL="")
        self.assertEqual(cfg.endpoint("FLASH", default), default)
        self.assertEqual(cfg.model("FLASH", "default"), "default")
        os.environ.update(RECALL_FLASH_URL=default + "/", RECALL_FLASH_MODEL="org/model")
        self.assertEqual(cfg.endpoint("FLASH", ""), default)
        self.assertEqual(cfg.model("FLASH", ""), "org/model")
        for invalid in ("http://host", "https://user@host", default + "?key=1", "https://host:70000"):
            os.environ["RECALL_FLASH_URL"] = invalid
            with self.assertRaises(ValueError):
                cfg.endpoint("FLASH", default)

    def test_local_extra_redactions_are_literal(self):
        os.environ["RECALL_REDACT_NAMES"] = "demo, demo.example"
        self.assertEqual(history_redaction._personal_names().sub("X", "DEMO.example demo"), "X X")
