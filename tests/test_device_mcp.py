"""Synthetic stdio and loopback server. No installed host or real profile."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import tempfile
from threading import Thread
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from adapters import device_mcp as bridge


class DeviceBridge(TestCase):
    def test_stdio_and_installer(self):
        root, child, proof = "rka_" + "r"*44, "rka_" + "c"*44, "b"*64
        calls = []
        machine = dict(computer="Fixture", system="Synthetic", hardware="Test")

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.path, self.headers["Authorization"], data, self.headers.get("MCP-Protocol-Version")))
                mime = "application/json"
                if self.path == "/v1/device/connect":
                    if data["program"] == "Denied":
                        self.send_error(403, root)
                        return
                    result = dict(token=child, client="a"*32, user="fixture", project="lab",
                                  channel=data["channel"], learning_proof=proof)
                elif "id" not in data:
                    self.send_response(202)
                    self.end_headers()
                    return
                else:
                    result = dict(jsonrpc="2.0", id=data["id"], result=dict(protocolVersion="2025-06-18"))
                    if data["method"] == "tools/list":
                        mime = "text/event-stream"
                        result["result"] = dict(tools=[])
                    if data["method"] == "tools/call":
                        result["result"] = dict(content=child)
                body = json.dumps(result).encode()
                if mime == "text/event-stream":
                    body = b": ping\r\n\r\nevent: message\r\ndata: " + body + b"\r\n\r\n"
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        Thread(target=server.serve_forever, daemon=True).start()
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(home)))
        self.enterContext(patch.object(bridge, "_machine", return_value=machine))
        config = dict(url="http://127.0.0.1:" + str(server.server_port), key=root,
                      program="Fixture", channel="mcp", agent="Sample")
        path = home / "device.json"
        path.write_text(json.dumps(config))
        path.chmod(0o600)
        self.assertEqual(bridge.connect(dict(config, channel="codex"))["learning_proof"], proof)
        uid = home / ".recall/device-id"
        self.assertEqual(uid.stat().st_mode & 0o777, 0o600)
        self.assertRegex(uid.read_text(), "^[0-9a-f]{32}$")
        requests = [
            dict(id=1, method="initialize", params=dict(clientInfo=dict(name="Fixture App", version="2.5"))),
            dict(method="notifications/initialized"), dict(id=2, method="tools/list"),
            dict(id=3, method="tools/call"), dict(id=4, method="initialize", params=dict(clientInfo=dict(name="Denied"))),
            dict(id=5, method="tools/list"),
        ]
        lines = b"".join(json.dumps(dict(r, jsonrpc="2.0")).encode() + b"\n" for r in requests)
        out = io.BytesIO()
        with patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO(lines))), patch("sys.stdout", SimpleNamespace(buffer=out)):
            bridge.serve(path)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4, 5])
        self.assertEqual(replies[1]["result"], dict(tools=[]))
        self.assertTrue(all("error" in r for r in replies[2:]))
        for secret in (root, child, proof, uid.read_text()):
            self.assertNotIn(secret.encode(), out.getvalue())
        self.assertEqual(len(calls), 7)
        self.assertEqual(calls[1][2], dict(installation=uid.read_text(), program="Fixture App", profile="Fixture",
                         version="2.5", agent="Sample", channel="mcp", **machine))
        for route, auth, data, version in calls:
            self.assertEqual(auth, "Bearer " + (child if route == "/mcp" else root))
            if route == "/mcp" and data["method"] != "initialize":
                self.assertEqual(version, "2025-06-18")
        path.chmod(0o644)
        with self.assertRaises(PermissionError):
            bridge._config(path)
        uid.rename(home / "saved")
        uid.symlink_to(home / "saved")
        with self.assertRaises(RuntimeError):
            bridge.connect(config)
        with self.assertRaises(RuntimeError):
            bridge.connect(dict(config, url="http://example.invalid"))
        self.assertEqual(len(calls), 7)
