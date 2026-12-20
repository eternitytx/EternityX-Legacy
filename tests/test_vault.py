"""Synthetic credentials only. No operating-system dialogs or original stores."""

import io
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest

from cryptography.exceptions import InvalidTag

from vault import Vault, SLOT, stream_masked
from sealed_import import Batch
from adapters.recall.client import blocked
from memory import secret


class VaultTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = Path(t.name)
        self.v = Vault(t.name, initialize=True)
        self.value = secrets.token_hex(14).encode()
        self.path = self.v.seal("a", "p", self.value)
        self.ref = "recall-key://" + self.path.stem

    def test_private_ciphertext_replay_and_bound_header(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.parent.stat().st_mode & 0o777, 0o700)
        raw = self.path.read_bytes()
        self.assertNotIn(self.value, raw)
        self.assertEqual(self.v.check(self.ref), {"owner": "a", "project": "p", "locked": False})
        self.assertEqual(self.path, self.v.seal("a", "p", self.value))
        self.assertEqual(self.path.read_bytes(), raw)
        other = self.v.seal("b", "p", self.value)
        self.assertNotEqual(self.path, other)
        other.write_bytes(raw)
        with self.assertRaises(PermissionError):
            self.v.check(other)
        box = json.loads(raw)
        box["box"] = "ABCD" + box["box"][4:]
        self.path.write_text(json.dumps(box))
        with self.assertRaises(InvalidTag):
            self.v.check(self.path)

    def test_no_unprotected_key_no_redirect_no_silent_regeneration(self):
        with self.assertRaises(ValueError):
            self.v.check("/etc/passwd")
        key = self.v.private / "vault-v1.key"
        key.chmod(0o644)
        self.assertRaises(PermissionError, Vault, self.home)
        key.chmod(0o600)
        key.write_bytes(secrets.token_bytes(32))
        self.assertRaises(PermissionError, Vault, self.home)
        key.unlink()
        self.assertRaises(PermissionError, Vault, self.home, initialize=True)
        self.path.unlink()
        self.path.symlink_to(self.v.private / "vault-v1.check")
        self.assertRaises(OSError, self.v.check, self.path)

    def test_bound_one_time_file_and_no_implicit_execution(self):
        child = """import os,sys
s=open(sys.argv[1],"rb").read()
assert len(s)==28 and s not in repr(sys.argv).encode() and s not in repr(os.environ).encode()
print(s.decode(),flush=True)
sys.stderr.buffer.write(s)
"""
        cmd = [sys.executable, "-I", "-c", child, SLOT]
        out = io.BytesIO()
        self.assertRaises(PermissionError, self.v.run, self.ref, cmd, out)
        self.v.authorize(self.ref, cmd, "allow")
        self.assertEqual(self.v.run(self.path, cmd, out), 0)
        self.assertEqual(out.getvalue(), b"********\n********")
        self.assertRaises(PermissionError, self.v.run, self.ref, cmd + ["oops"], out)
        self.assertRaises(ValueError, self.v.run, self.ref, cmd + [SLOT], out)
        self.v.revoke(self.ref)
        self.assertRaises(PermissionError, self.v.run, self.ref, cmd, out)
        held = self.v.seal("a", "r", self.value, True)
        self.assertRaises(PermissionError, self.v.authorize, held, cmd, "allow")

    def test_cli_double_dash_and_pipe(self):
        import vault

        args = [sys.executable, "-B", vault.__file__]
        env = dict(PATH="/usr/bin:/bin", HOME=str(self.home))
        result = subprocess.run(
            args + ["add", "--pipe", "--owner", "a", "--project", "p"],
            env=env,
            input=self.value,
            capture_output=True,
            check=True,
        )
        self.assertEqual(result.stdout.decode().strip().splitlines(), [self.ref, str(self.path)])
        cmd = [sys.executable, "-I", "-c", "import sys;print(open(sys.argv[1]).read())", SLOT]
        self.v.authorize(self.path, cmd, "allow")
        result = subprocess.run(
            args + ["run", str(self.path), "--", *cmd], env=env, capture_output=True, check=True
        )
        self.assertEqual(result.stdout, b"********\n")

    def test_trailing_and_cross_chunk_echo_masking(self):
        before = b"z" * 32766
        out = io.BytesIO()
        stream_masked(io.BytesIO(before + self.value * 2 + b"x"), out, self.value)
        self.assertEqual(out.getvalue(), before + b"****************x")

    def test_quoted_values_and_numeric_pins(self):
        for text in (
            'token = "fake37383"',
            "口令改为 `673281`",
            "密码“534291”",
            '"api_key":"fake"',
            "authorization: Basic xxxx",
            "密码=txt",
            "访问码为123456",
        ):
            self.assertTrue(blocked(text))
            self.assertTrue(secret(text))
        self.assertFalse(blocked("task-abcdefghijklmnop"))
        self.assertFalse(blocked(self.ref))
        with self.assertRaises(ValueError):
            Batch(None).protect("token=" + self.value.decode(), "a", "p", False, set())

    def test_reject_exact_pastes_without_loading_a_decryption_key(self):
        import os
        from unittest.mock import patch
        from file_guard import known

        with patch.dict(os.environ, {"RECALL_FILE_GUARD": str(self.v.private / "reject")}):
            self.assertFalse(known("无凭据内容"))
            (self.v.private / "vault-v1.key").unlink()
            self.assertTrue(secret("内容是" + self.value.decode() + "。"))
            self.assertTrue(known(self.value.decode()))
            self.assertFalse(known(self.ref))
            (self.v.private / "reject" / (self.path.stem + ".reject")).unlink()
            self.assertRaises(PermissionError, known, "some text")

    def test_local_scan_never_reuses_old_decisions_after_rotation(self):
        import file_guard
        from unittest.mock import patch

        pepper = b"T" * 32
        text = "合成的本地记录，重复检查不应重复逐字节扫描。" * 4
        old = pepper, {5: {"0"*64}}
        new = pepper, {6: {file_guard.fingerprint(pepper, "合成".encode())}}
        with patch.object(file_guard, "configured", return_value=old), \
                patch.object(file_guard, "fingerprint", wraps=file_guard.fingerprint) as check:
            with file_guard.local_scan():
                self.assertFalse(file_guard.known(text))
                first = check.call_count
                self.assertFalse(file_guard.known(text))
                self.assertEqual(check.call_count, first)
            self.assertFalse(file_guard.known(text))
            self.assertGreater(check.call_count, first)
        with patch.object(file_guard, "configured", side_effect=[old, new]), \
                self.assertRaises(PermissionError), file_guard.local_scan():
            file_guard.known(text)
        with patch.object(file_guard, "configured", return_value=new), file_guard.local_scan():
            self.assertTrue(file_guard.known(text))

    def test_hidden_dialog_pipe_saves_only_private_reference(self):
        import os
        from unittest.mock import patch
        from local_keys import ask, add_reference
        from memory import Store
        from test_store import Stub
        from library import search, read

        (self.v.root / "config").mkdir(mode=0o700)
        cfg = self.v.root / "config" / "studio.json"
        cfg.write_text('{"user":"a","project":"p"}')
        cfg.chmod(0o600)
        store = Store(self.v.root / "data", Stub())
        a = store.auth(store.issue("a", "p", "Studio", "studio", True))
        b = store.auth(store.issue("b", "p", "Studio", "studio", True))
        before = store.state(a)["version"]
        other = store.state(b)["version"]
        with patch(
            "subprocess.run",
            side_effect=[
                subprocess.CompletedProcess([], 0, b"sample\n"),
                subprocess.CompletedProcess([], 0, self.value + b"\n"),
            ],
        ) as run:
            label, text = json.loads(ask())
            self.assertEqual(label, "sample")
            self.assertIn("hidden answer", str(run.call_args))
            self.assertNotIn(self.value.decode(), str(run.call_args_list))
        with patch.dict(os.environ, {"RECALL_FILE_GUARD": str(self.v.private / "reject")}):
            for _ in range(2):
                ref = add_reference(self.v, label, text.encode())
                self.assertEqual(ref, self.ref)
            self.assertRaises(ValueError, add_reference, self.v, text, self.value)
            self.assertRaises(ValueError, store.save, a, dict(title="故意误贴", body="值" + text))
            self.assertRaises(ValueError, store.search, a, text)
            self.assertNotEqual(before, store.state(a)["version"])
            self.assertEqual(other, store.state(b)["version"])
            one = search(store, a, admin=True, sealed=True)
            self.assertEqual(one["total"], 1)
            self.assertEqual(search(store, b, admin=True, sealed=True)["total"], 0)
            doc = read(store, a, one["items"][0]["id"], admin=True)
            self.assertIn(ref, doc["body"])
            self.assertFalse(store.state(a)["notes"])
            self.assertNotIn(self.value, (self.v.root / "data" / "recall.sqlite").read_bytes())
