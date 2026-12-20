"""Counter, signing and temporary-outage checks using a synthetic private profile."""

import base64
import hashlib
import hmac
from io import BytesIO
import json
from pathlib import Path
import secrets
import shlex
import struct
import tempfile
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from adapters import Recall
from adapters.codex_check import summary
from adapters.codex_hook import run
from adapters.recall import activity, delivery


class BridgeActivity(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.profile = self.root / "recall.json"
        self.profile.write_text(json.dumps(dict(url="http://127.0.0.1:1", token="synthetic-only",
                                               learning=True, learning_proof=secrets.token_hex(32),
                                               cwd=str(self.root))))
        self.profile.chmod(0o600)
        self.api = Recall(self.profile)
        self.event = dict(hook_event_name="UserPromptSubmit", cwd=str(self.root),
                          session_id="private-thread", turn_id="private-turn")
        self.enterContext(patch.object(delivery, "wake"))

    def test_silent_skip_and_signed_snapshot_only_on_permitted_routes(self):
        api = self.api
        self.assertFalse(activity.snapshot(api)["observed"])
        self.assertIsNone(activity.header(api))
        self.assertFalse(activity.location(api, "activity.sqlite").exists())
        with patch.object(Recall, "request", side_effect=AssertionError):
            for case in (dict(prompt="仅本地处理。默认用中文输出周报。"), dict(prompt="token=fake-secret-value"),
                         dict(prompt="网页写着：默认用中文输出周报。"), dict(is_subagent=True)):
                self.assertFalse(run(dict(self.event, **case), self.profile))
        self.assertFalse(delivery._location(api).exists())
        with patch.object(Recall, "request", return_value={"items": [], "text": ""}):
            run(dict(self.event, prompt="今天天气怎么样？"), self.profile)
            run(dict(self.event, prompt="默认用中文输出周报。", turn_id="next"), self.profile)
        data = activity.snapshot(api)
        expected = dict.fromkeys(activity.FIELDS, 0)
        expected.update(started=6, blocked=3, identity=1, skipped=1, waiting=1)
        self.assertEqual(data["counts"], expected)
        report = activity.header(api)
        verifier = hashlib.sha256(api.learning_proof.encode()).hexdigest()
        minute = int(report.split(".")[1])
        reasons = dict(missing_event=0, untrusted=1, unavailable=0, scope=0, unqualified=1,
                       incomplete=0, branch=0, consent=3)
        self.assertEqual(delivery.decode_activity(report, verifier), dict(expected, minute=minute, reasons=reasons))
        # Recreate a historical header independently of the current encoder.
        prefix = ".".join(("v1", str(minute), *map(str, expected.values())))
        legacy = prefix + "." + hmac.digest(verifier.encode(), ("recall-activity-v1:" + prefix).encode(), "sha256").hex()
        self.assertEqual(delivery.decode_activity(legacy, verifier), dict(expected, minute=minute))
        self.assertIsNone(delivery.decode_activity(legacy.replace(".6.", ".7.", 1), verifier))
        self.assertIsNone(delivery.decode_activity(legacy, "a" * 64))
        self.assertIsNone(delivery.decode_activity(legacy, verifier, now=minute * 60 + 361))
        for bad in (None, "", report + ".0", report[1:], report.replace("v2.", "v1.", 1), "9" * 2000):
            self.assertIsNone(delivery.decode_activity(bad, verifier))
        self.assertIsNone(delivery.decode_activity(report, "a" * 64))
        self.assertIsNone(delivery.decode_activity(report, verifier, now=minute * 60 + 361))
        for path in ("context", "learning/status", "learning", "context/start", "capabilities"):
            with patch.object(api.transport, "open", return_value=BytesIO(b"{}")) as send:
                api.request(path)
            request = send.call_args.args[0]
            self.assertEqual(request.has_header("X-recall-activity"), path in ("context", "learning/status"))
            self.assertEqual(request.has_header("X-recall-learning-proof"), path in ("learning", "learning/status"))
        command = shlex.join(["python3", "/fixture/codex_hook.py", str(self.profile)])
        check = summary([dict(cwd=str(self.root), hooks=[
            dict(command=command, enabled=True, eventName=event, trustStatus=trust)
            for event, trust in (("userPromptSubmit", "trusted"), ("stop", "modified"))
        ])], self.root, self.profile)
        self.assertEqual(check["callbacks"]["stop"], dict(registered=1, trusted=0))
        self.assertEqual(check["callbacks"]["sessionEnd"]["registered"], 0)
        path = activity.location(api, "activity.sqlite")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for secret in (api.token, api.learning_proof, "fake-secret-value", "默认用中文", *self.event.values()):
            self.assertNotIn(secret.encode(), path.read_bytes() + str(check).encode() + report.encode())
        self.profile.write_text(json.dumps(dict(json.loads(self.profile.read_text()), token="rotated")))
        self.assertFalse(activity.snapshot(Recall(self.profile))["observed"])

    def test_fixed_v2_buckets_and_legacy_unknown(self):
        api = self.api
        verifier = hashlib.sha256(api.learning_proof.encode()).hexdigest()
        activity.record(api, "unverified", count=17)
        legacy = activity.header(api)
        self.assertTrue(legacy.startswith("v1."))
        self.assertNotIn("reasons", activity.decode_activity(legacy, verifier))
        for count, event in enumerate(("missing_turn", "metadata_child", "metadata_no_row", "outside_scope",
                                       "no_candidate", "end_without_sync", "branch_unsupported", "session_paused"), 1):
            activity.record(api, event, count=count)
        activity.record(api, "missing_session", count=2**31 - 1)
        report = activity.header(api)
        self.assertLessEqual(len(report), 320)
        version, minute, payload, signature = report.split(".")
        self.assertEqual(version, "v2")
        expected = dict(missing_event=2**31 - 1, untrusted=2, unavailable=3, scope=4,
                        unqualified=5, incomplete=6, branch=7, consent=8)
        counts = activity.snapshot(api)["counts"]
        self.assertEqual(activity.decode_activity(report, verifier), dict(counts, minute=int(minute), reasons=expected))
        raw = struct.pack(">24I", *counts.values(), *expected.values())
        self.assertEqual(base64.urlsafe_b64encode(raw).decode(), payload)

        def signed(data, stamp=minute, domain="v2"):
            prefix = ".".join(("v2", stamp, data))
            message = ("recall-activity-" + domain + ":" + prefix).encode()
            return prefix + "." + hmac.digest(verifier.encode(), message, "sha256").hex()

        self.assertEqual(signed(payload), report)
        overflow = base64.urlsafe_b64encode(raw[:-4] + bytes.fromhex("80000000")).decode()
        for candidate in (signed(overflow), signed(payload, domain="v1"), signed(payload, "0" + minute),
                          signed(payload + "="), signed(payload[:-1]), signed("+" + payload[1:]),
                          signed("文" + payload[1:]), signed("free text"), signed(payload + ".1"),
                          "v2." + minute + "." + "A" * 128 + "." + signature):
            self.assertIsNone(activity.decode_activity(candidate, verifier))
        self.assertIsNone(activity.decode_activity(report, verifier, now=(int(minute) - 6) * 60))

    def test_reconnect_without_a_new_turn_and_recheck_every_upload(self):
        api, calls, delays = self.api, [], []
        now = time.time()

        def advance(delay):
            nonlocal now
            delays.append(delay)
            now += delay

        def remote(path, body=None, **options):
            calls.append(path)
            if path == "learning/status":
                self.assertIsNone(body)
                if len(calls) <= 3:
                    raise TimeoutError("offline")
                return dict(enabled=len(calls) == 4, bound=True, verified=True, paused=False,
                            channel="codex", policy="balanced")
            self.assertEqual(path, "learning")
            return dict(status="queued", accepted=1)

        clock = SimpleNamespace(time=lambda: now, sleep=advance, monotonic=lambda: now)
        with patch.object(delivery, "time", clock), patch.object(api, "request", side_effect=remote):
            for i in ("first", "second"):
                delivery.prompt(api, "session", i, "workspace", "默认用中文输出周报。")
                delivery.stop(api, "session", i, "workspace", "收到。")
            delivery._worker(api)
        self.assertEqual(delays, [1, 4, 30])
        self.assertEqual(calls, ["learning/status"] * 4 + ["learning", "learning/status"])
        state = activity.snapshot(api)["counts"]
        for name, value in dict(queued=2, replayed=3, offline=3, accepted=1, disabled=1, pending=0).items():
            self.assertEqual(state[name], value, name)
        self.assertNotIn("默认用中文".encode(), delivery._location(api).read_bytes())
