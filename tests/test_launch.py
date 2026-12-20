"""Launcher and guided setup guardrails. No SSH, browser, or actual credentials."""

import json
import os
import socket
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import preview
from adapters import Recall
from onboard import configuration
from recall import open_studio


class TestLocalLaunch(unittest.TestCase):
    def setUp(self):
        location = tempfile.TemporaryDirectory()
        self.addCleanup(location.cleanup)
        self.dir = Path(location.name)

    def test_ticket_uses_direct_loopback_and_checks_instance_before_issue(self):
        class Health(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.server.paths.append(self.path)
                self.send_response(self.server.status)
                if self.server.status == 302:
                    self.send_header("Location", "/elsewhere")
                self.end_headers()
                self.wfile.write(b'{"service":"Recall","instance":"lab"}')

        server = self.enterContext(HTTPServer(("127.0.0.1", 0), Health))
        server.paths, server.status = [], 200
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        store = Mock()
        store.issue.return_value = "synthetic"
        port = server.server_port
        # This port is reserved but has no listener.
        proxy = self.enterContext(socket.socket())
        proxy.bind(("127.0.0.1", 0))
        blocked = f"http://127.0.0.1:{proxy.getsockname()[1]}"
        with patch.dict(os.environ, {"http_proxy": blocked, "no_proxy": "", "RECALL_INSTANCE": "lab"}), \
                patch("webbrowser.open") as launch:
            open_studio(store, "owner", "test", port)
            launch.assert_called_once_with(f"http://127.0.0.1:{port}/#synthetic")
            os.environ["RECALL_INSTANCE"] = "wrong"
            with self.assertRaises(RuntimeError):
                open_studio(store, "owner", "test", port)
            os.environ["RECALL_INSTANCE"] = "lab"
            server.status = 302
            with self.assertRaises(RuntimeError):
                open_studio(store, "owner", "test", port)
        self.assertEqual(server.paths, ["/health"] * 3)
        store.issue.assert_called_once()
        launch.assert_called_once()

    def test_disabled_by_default_and_key_stays_in_file(self):
        self.assertEqual(preview.assist_options(self.dir), {})
        cfg = self.dir / "assist.json"
        cfg.write_text(json.dumps({"url": "https://example.org/complete", "model": "test"}))
        cfg.chmod(0o644)
        with self.assertRaises(RuntimeError):
            preview.assist_options(self.dir)
        cfg.chmod(0o600)
        key = self.dir / "assist.key"
        key.write_text("never-return-me")
        key.chmod(0o600)
        self.assertRaises(RuntimeError, preview.assist_options, self.dir)
        key.unlink()
        ref = "recall-key://" + "1" * 32
        cfg.write_text(json.dumps({"url": "https://example.org", "model": "fixture", "key_file": ref}))
        opts = preview.assist_options(self.dir)
        self.assertEqual(opts["RECALL_ASSIST_KEY_FILE"], ref)
        cfg.write_text(
            json.dumps(
                {"url": "https://example.org", "model": "fixture", "key_file": "/tmp/legacy.key"}
            )
        )
        self.assertRaises(ValueError, preview.assist_options, self.dir)
        cfg.write_text(json.dumps({"url": "https://example.org", "model": "fixture", "key": "test"}))
        with self.assertRaises(RuntimeError):
            preview.assist_options(self.dir)
        cfg.write_text(json.dumps({"url": "http://example.org", "model": "fixture"}))
        with self.assertRaises(ValueError):
            preview.assist_options(self.dir)

    def test_preview_instance_checks(self):
        data = {"service": "Recall", "dimensions": 512, "instance": "valid"}
        with patch.object(preview, "request", return_value=data):
            self.assertEqual(preview.verified({"instance": "valid"}), data)
            with self.assertRaises(RuntimeError):
                preview.verified({"instance": "other"})
        with self.assertRaises(ValueError):
            preview.remote("a;unexpected", "ticket")
        with self.assertRaises(ValueError):
            preview.remote("123abcd", "other")

    def test_setup_does_not_retarget_or_reuse_unsafe_files(self):
        file = self.dir / "recall.json"
        token = "A" * 48

        def put(**kw):
            file.write_text(json.dumps(dict(url=preview.URL, token=token, capture="off") | kw))
            file.chmod(0o644)

        put(url="https://example.org")
        self.assertRaises(RuntimeError, configuration, file, preview.URL)
        self.assertEqual(file.stat().st_mode & 0o777, 0o644)
        put(capture="drafts")
        self.assertRaises(RuntimeError, configuration, file, preview.URL)
        put()
        link = self.dir / "second"
        link.symlink_to(file)
        self.assertRaises(RuntimeError, configuration, link, preview.URL)
        self.assertEqual(configuration(file, preview.URL).token, token)
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)

    def test_sdk_rejects_nonconfirmed_and_unsafe_values_before_network(self):
        file = self.dir / "sdk.json"
        file.write_text(json.dumps(dict(url=preview.URL, token="A" * 48)))
        file.chmod(0o600)
        client = Recall(file)
        with patch.object(client, "request") as send:
            self.assertRaises(ValueError, client.propose, "title", "body", event_id="e1")
            self.assertRaises(
                ValueError, client.propose, "title", "token:abcdef", event_id="e2", confirmed=True
            )
            self.assertRaises(ValueError, client.read, "../studio/state")
            self.assertRaises(ValueError, client.classify, "title", "password=test")
            send.assert_not_called()
