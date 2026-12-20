import asyncio
import json
import os
import sys
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def check(file, expected):
    key = json.loads(Path(file).read_text())["token"]
    url = "http://127.0.0.1:" + os.environ["RECALL_PORT"] + "/mcp"
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + key}, trust_env=False) as http:
        async with streamable_http_client(url, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                info = await session.initialize()
                tools = await session.list_tools()
                names = {t.name for t in tools.tools}
                print("Negotiated", info.protocolVersion, "tools", sorted(names))
                assert ("recall_propose" in names) == (expected == "write")

                async def call(name, **kwargs):
                    result = await session.call_tool(name, arguments=kwargs)
                    assert not result.isError, result
                    return json.loads(result.content[0].text)

                caps = await call("recall_capabilities")
                assert caps["access"] == expected
                if os.environ.get("RECALL_TEST_HANDOFF") == "1":
                    from host_handoff import QUERY, verify

                    assert "recall_handoff" in names
                    if expected == "write":
                        verify(await call("recall_handoff", **QUERY))
                        assert not (await call("recall_handoff", topic=QUERY["topic"]))["items"]
                    else:
                        denied = await session.call_tool("recall_handoff", arguments=QUERY)
                        assert denied.isError and "unauthorized" in denied.content[0].text
                docs = await call("recall_search", query="青枫样本", target="library")
                assert docs["total"] == (13 if expected == "write" else 0)
                if expected == "write":
                    assert (
                        "独立资料"
                        in (
                            await call(
                                "recall_read", memory_id=docs["items"][0]["id"], target="library"
                            )
                        )["body"]
                    )
                matches = await call("recall_search", query="海星九号")
                if expected == "write":
                    assert any("海星九号" in n["body"] for n in matches["items"])
                    draft = await call(
                        "recall_propose",
                        title="测试项",
                        body="只有审核通过才生效",
                        event_id="via-streamable",
                    )
                    assert draft["status"] == "draft"
                else:
                    assert not matches["items"]
                print(caps["client"], caps["access"], "passed")


async def run():
    async with httpx.AsyncClient(trust_env=False) as http:
        r = await http.post("http://127.0.0.1:" + os.environ["RECALL_PORT"] + "/mcp", json={})
        assert r.status_code == 401, r
    await asyncio.gather(check(sys.argv[1], "write"), check(sys.argv[2], "read"))


if __name__ == "__main__":
    asyncio.run(run())
