"""Verify the exact outgoing data and fail-closed model handling with an offline loopback fixture."""

import json
import os
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch

from assist import Assistant


@contextmanager
def fixture(expected=None):
    calls = []

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if expected is not None and self.headers.get("Authorization") != "Bearer " + expected:
                self.send_error(401)
                return
            calls.append(data)
            input_text = data["messages"][1]["content"]
            out = {
                "title": "青枫下一步",
                "body": "计划在周三复核验收结果。",
                "kind": "decision",
                "scope": "shared",
            }
            model = "test-model" if input_text != "返回错误模型" else "not-requested"
            message = {"message": {"content": json.dumps(out)}, "finish_reason": "stop"}
            b = json.dumps({"choices": [message], "model": model}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions", calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


class TestAssist(unittest.TestCase):
    def test_no_route_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(Assistant.config())
        with patch.dict(
            os.environ, dict(RECALL_ASSIST_URL="http://example.com", RECALL_ASSIST_MODEL="test")
        ):
            self.assertRaises(ValueError, Assistant.config)

    def test_refine(self):
        with fixture() as (url, calls):
            agent = Assistant(url, "test-model", None)
            proposal = agent.refine("项目计划周三复核。")
            self.assertEqual(proposal["kind"], "decision")
            self.assertNotIn("scope", proposal)
            self.assertEqual(calls[0]["messages"][1], {"role": "user", "content": "项目计划周三复核。"})
            self.assertEqual(set(calls[0]), {"model", "messages", "stream"})
            self.assertRaises(ValueError, agent.refine, "返回错误模型")
            self.assertRaises(ValueError, agent.refine, "个人邮件 contact@example.com")
            self.assertRaises(ValueError, agent.refine, "192.168.1.22")
            self.assertRaises(ValueError, agent.refine, "密码：123456")
            self.assertEqual(len(calls), 2)

    def test_bound_reference_is_used_only_for_the_selected_loopback_route(self):
        import tempfile
        import secrets
        from vault import Vault

        value = secrets.token_hex(14)
        with tempfile.TemporaryDirectory() as t, fixture(value) as (url, calls):
            vault = Vault(t, initialize=True)
            path = vault.seal("person", "project", value.encode())
            with patch("vault.Vault", return_value=vault):
                agent = Assistant(url, "test-model", path)
                self.assertRaises(ValueError, agent.refine, "未绑定")
                vault.model_binding(path, url, "test-model", allow=True)
                bad = Assistant(url + "-else", "test-model", path)
                other = Assistant(url, "test-model2", path)
                self.assertRaises(ValueError, bad.refine, "不能变更地址")
                self.assertRaises(ValueError, other.refine, "不能变更模型")
                self.assertRaises(ValueError, agent.refine, "请查recall-key://" + path.stem)
                self.assertEqual(len(calls), 0)
                self.assertEqual(agent.refine("提交测试")["kind"], "decision")
                self.assertNotIn(value, json.dumps(calls))
                vault.revoke(path)
                self.assertRaises(ValueError, agent.refine, "已撤销")
                self.assertEqual(len(calls), 1)
