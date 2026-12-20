"""Run the generated hook against a disposable instance of the matching server."""

import importlib.util
import json
import shlex
import subprocess
import unittest
import uuid

from connect import provision
from test_project_draft import HostLab


@unittest.skipUnless(importlib.util.find_spec("session_context"), "Requires the session starter service")
class StartupStoreTest(HostLab):
    def test_authorized_revision_only_and_removal(self):
        studio = self.store.auth(self.studio)
        reader = self.store.auth(self.reader)

        def hook(token):
            self.config.write_text(json.dumps(dict(url=self.url, token=token)))
            profile = provision(self.home / str(uuid.uuid4()), self.config, "codex", self.home,
                                capture="off", startup=True)
            rules = json.loads((profile / "hooks.json").read_text())["hooks"]
            return shlex.split(rules["SessionStart"][0]["hooks"][0]["command"])

        def start(command):
            event = dict(hook_event_name="SessionStart", session_id=str(uuid.uuid4()),
                         cwd=str(self.home), source="startup")
            result = subprocess.run(command, input=json.dumps(event), text=True, capture_output=True,
                                    check=True, timeout=6, cwd=self.home)
            self.assertFalse(result.stderr)
            return json.loads(result.stdout).get("hookSpecificOutput", {}).get("additionalContext", "")

        def manage(op, note):
            result = self.http.post("/v1/studio/startup", headers={"Authorization": "Bearer " + self.studio},
                                    json=dict(op=op, client=reader["id"], note=note["id"], revision=note["revision"]))
            self.assertEqual(result.status_code, 200)

        command = hook(self.reader)
        self.assertFalse(start(command))
        fields = dict(kind="fact", scope="private", title="青枫")
        first = self.store.save(studio, dict(fields, body="只在隔离空间验收。"))
        manage("pin", first)
        self.assertIn("只在隔离空间验收。", start(command))
        self.assertFalse(start(hook(self.writer)))
        self.assertFalse(start(hook(self.store.issue("member", "lab", "Reader", "read", True))))
        manage("remove", first)
        self.assertFalse(start(command))
        manage("pin", first)
        second = self.store.save(studio, dict(fields, body="更新后的记忆。",
                                              id=first["id"], revision=first["revision"]))
        self.assertFalse(start(command))
        manage("pin", second)
        context = start(command)
        self.assertIn("更新后的记忆。", context)
        self.assertNotIn("只在隔离空间验收。", context)
        manage("remove", second)
        self.assertFalse(start(command))
        self.inference.assert_not_called()
