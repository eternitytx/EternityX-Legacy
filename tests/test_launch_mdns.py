"""Synthetic OpenSSH results only. No SSH configuration, network or control socket."""

import subprocess
import unittest
from unittest.mock import patch

import preview


DNS = "ssh: Could not resolve hostname lab.local: nodename nor servname provided, or not known\r\n"
CONFIG = "host lab-host\nhostname Lab.local\nhostkeyalias 172.20.1.8\n"


def reply(code=0, out="", error=""):
    return subprocess.CompletedProcess([], code, stdout=out, stderr=error)


class LauncherDNS(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(preview, "HOST", "lab-host"))
        self.run = self.enterContext(patch.object(preview.subprocess, "run"))
        self.enterContext(patch.object(preview, "listening", return_value=False))
        self.enterContext(patch.object(preview, "CONTROL", "/synthetic/control.sock"))

    def failure(self, args, message=DNS):
        with open(args[args.index("-E") + 1], "w") as log:
            log.write(message)
        return reply(255)

    def assert_retry(self, first, retry):
        index = first.index(preview.HOST)
        self.assertIn("BatchMode=yes", first)
        self.assertEqual(first[index - 2], "-E")
        self.assertEqual(retry, first[:index - 2] + [
            "-o", "Hostname=172.20.1.8", "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
        ] + first[index:])

    def test_original_first_and_only_one_verified_retry(self):
        self.run.return_value = reply(out="{}")
        self.assertEqual(preview.remote("123abcd", "ticket"), {})
        self.run.assert_called_once()
        self.run.reset_mock()

        def run(args, **kwargs):
            if "-E" in args:
                return self.failure(args)
            return reply(out=CONFIG if "-G" in args else "{}")

        self.run.side_effect = run
        self.assertEqual(preview.remote("123abcd", "ticket"), {})
        first, config, retry = [c.args[0] for c in self.run.call_args_list]
        self.assertEqual(config, preview.SSH + ["-G", preview.HOST])
        self.assert_retry(first, retry)

    def test_never_repeat_remote_action_after_other_errors_or_output(self):
        for result in (
            reply(1, error=DNS), reply(255, error=DNS), reply(255, "partial", DNS),
            reply(1, error="Recall · synthetic failure"),
        ):
            with self.subTest(error=result.stderr):
                self.run.reset_mock()
                self.run.side_effect = [result]
                with self.assertRaises(RuntimeError):
                    preview.remote("123abcd", "stop")
                self.run.assert_called_once()

    def test_local_ssh_failures_other_than_mdns_are_final(self):
        for message in ("Permission denied (publickey).", "Host key verification failed.\n",
                        DNS + "Host key verification failed.\n", "Connection timed out",
                        DNS.replace("lab.local", "example.org")):
            with self.subTest(message=message):
                self.run.reset_mock()
                self.run.side_effect = lambda args, **kw: self.failure(args, message)
                with self.assertRaises(RuntimeError):
                    preview.remote("123abcd", "ticket")
                self.run.assert_called_once()

    def test_missing_mismatched_ambiguous_or_non_lan_pin(self):
        configs = [reply(1, CONFIG), reply(out="hostname lab.local\n"),
                   reply(out=CONFIG.replace("Lab.local", "other.local")),
                   reply(out=CONFIG + "hostkeyalias 10.0.0.3\n")]
        for value in ("none", "localhost", "8.8.8.8", "127.0.0.1", "169.254.1.1", "172.32.1.2",
                      "192.0.2.1", "::1", "10.1.2.3 -o Bad=yes"):
            configs.append(reply(out=CONFIG.replace("172.20.1.8", value)))
        for config in configs:
            self.run.reset_mock()
            self.run.side_effect = lambda args, **kw: self.failure(args) if "-E" in args else config
            with self.assertRaises(RuntimeError):
                preview.remote("123abcd", "start")
            self.assertEqual(self.run.call_count, 2)

    def test_tunnel_preserves_forward_and_fails_closed_on_retry(self):
        def run(args, **kwargs):
            if "-O" in args:
                return reply(255)
            if "-G" in args:
                return reply(out=CONFIG)
            self.assertIn("ExitOnForwardFailure=yes", args)
            return self.failure(args) if "-E" in args else reply(255)

        self.run.side_effect = run
        with self.assertRaises(subprocess.CalledProcessError):
            preview.tunnel("start")
        check, first, config, retry = [c.args[0] for c in self.run.call_args_list]
        self.assertIn("check", check)
        self.assertIn("-G", config)
        self.assertIn("-L", first)
        self.assert_retry(first, retry)

    def test_control_stop_does_not_connect(self):
        self.run.side_effect = [reply(), reply()]
        preview.tunnel("stop")
        self.assertEqual([call.args[0][-2] for call in self.run.call_args_list], ["check", "exit"])
