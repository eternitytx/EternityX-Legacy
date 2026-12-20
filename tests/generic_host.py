"""An unmodified Python MCP client with no Codex/Hermes imports."""

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def smoke(config):
    command = StdioServerParameters(
        command=sys.executable, args=["-B", "adapters/mcp_stdio.py", "--config", str(config)]
    )
    async with stdio_client(command) as (read, write), ClientSession(read, write) as client:
        negotiated = await client.initialize()
        assert negotiated.serverInfo.name == "Recall"
        tools = await client.list_tools()

        async def call(name, **values):
            r = await client.call_tool(name, arguments=values)
            assert not r.isError, r
            return json.loads(r.content[0].text)

        grants = await call("recall_capabilities")
        if os.environ.get("RECALL_TEST_HANDOFF") == "1":
            from host_handoff import QUERY, verify

            verify(await call("recall_handoff", **QUERY))
            assert not (await call("recall_handoff", topic=QUERY["topic"]))["items"]
        docs = await call("recall_search", query="青枫样本", target="library")
        assert docs["total"] == 13
        assert (
            "独立资料"
            in (await call("recall_read", memory_id=docs["items"][0]["id"], target="library"))["body"]
        )
        hits = (await call("recall_search", query="青枫排期"))["items"]
        assert {n["client"] for n in hits} == {"Codex", "Hermes"}
        assert all(n["status"] == "active" for n in hits)
        n = await call("recall_read", memory_id=hits[0]["id"])
        assert n["title"] == hits[0]["title"]
        print(
            grants["client"],
            negotiated.protocolVersion,
            "tools",
            len(tools.tools),
            "found both hosts and read by id",
        )


if __name__ == "__main__":
    asyncio.run(smoke(Path(sys.argv[1]).resolve()))
