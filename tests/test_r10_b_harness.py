"""SDK drives only the new fixture. Never use a personal MCP client."""
import asyncio
import json
from pathlib import Path
import select
import subprocess
import sys
import tempfile
from unittest import TestCase

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SCRIPT = str(Path(__file__).with_name("r10_b_harness.py").resolve())


class Walkthrough(TestCase):
    def test_local_receipt(self):
        with tempfile.TemporaryDirectory() as lab:
            self.lab = str(Path(lab).resolve())
            self.args = ["-I", "-B", SCRIPT]
            with subprocess.Popen([sys.executable, *self.args, "serve", self.lab], text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as admin:
                self.admin = admin
                try:
                    self.assertEqual(self.command(), {"status": "ready"})
                    self.assertFalse(self.command("revoke")["revoked"])
                    self.assertFalse(self.command("downgrade")["reader_ready"])
                    asyncio.run(self.walk())
                    result = self.command("receipt")
                    self.assertEqual(result, dict(writer=True, revoked=True, same_session_denied=True,
                                                  reader_ready=True, read_only=True,
                                                  one_private_draft=True, passed=True))
                finally:
                    if admin.poll() is None:
                        admin.stdin.write("quit\n")
                        admin.stdin.flush()
                        admin.wait(12)
                self.assertEqual(admin.returncode, 0)
                self.assertFalse(list(Path(self.lab).iterdir()))

    def command(self, command=None):
        if command:
            self.admin.stdin.write(command + "\n")
            self.admin.stdin.flush()
        self.assertTrue(select.select([self.admin.stdout], [], [], 20)[0])
        line = self.admin.stdout.readline()
        self.assertTrue(line, "fixture stopped")
        data = json.loads(line)
        self.assertTrue(all(type(v) is bool or v == "ready" for v in data.values()))
        return data

    async def walk(self):
        for role in ("writer", "reader"):
            params = StdioServerParameters(command=sys.executable, args=[*self.args, role, self.lab])
            async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
                await session.initialize()
                tools = {t.name for t in (await session.list_tools()).tools}
                expected = {"recall_capabilities", "recall_search", "recall_read"}
                self.assertEqual(tools, expected | ({"recall_propose"} if role == "writer" else set()))
                async def call(name, args):
                    reply = await session.call_tool(name, args)
                    self.assertFalse(reply.isError, name)
                    return json.loads(reply.content[0].text)

                query = {"query": "青枫"}
                item, = (await call("recall_search", query))["items"]
                read = {"memory_id": item["id"]}
                self.assertEqual((await call("recall_read", read))["body"], "试验地点甲机")
                draft = dict(title="青枫补充", body="待核验", event_id="f15-one")
                if role == "writer":
                    self.assertEqual((await call("recall_propose", draft))["status"], "draft")
                    self.assertTrue(self.command("revoke")["revoked"])
                    self.assertFalse(self.command("downgrade")["reader_ready"])
                    self.assertTrue((await session.call_tool("recall_search", query)).isError)
                    self.assertTrue((await session.call_tool("recall_read", read)).isError)
                    self.assertFalse(self.command("receipt")["same_session_denied"])
                self.assertTrue((await session.call_tool("recall_propose", draft)).isError)
                if role == "writer":
                    self.assertTrue(self.command("downgrade")["reader_ready"])
