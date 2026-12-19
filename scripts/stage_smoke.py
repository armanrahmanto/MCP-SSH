"""Side-by-side STDIO acceptance and coding benchmark on the staged pilot only."""
import asyncio
import json
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main(config):
    server = StdioServerParameters(command=sys.executable,
                                  args=["-B", "-m", "mcp_ssh", "--prepare-delegation", config])
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = {tool.name for tool in (await client.list_tools()).tools}
            assert tools == {"workspace","inspect","execute","patch","validate","git","job","checkpoint"}, tools
            calls = request_bytes = response_bytes = 0

            async def call(tool, action, payload, request_id, revision=None):
                nonlocal calls, request_bytes, response_bytes
                request = dict(version="1.0",workspace_id="pilot",request_id=request_id,
                               action=action,payload=payload)
                if revision is not None:
                    request["expected_revision"] = revision
                request_bytes += len(json.dumps(request,ensure_ascii=False,separators=(",",":")).encode())
                result = await client.call_tool(tool, {"request":request})
                assert not result.isError, result
                data = result.structuredContent or json.loads(result.content[0].text)
                response_bytes += len(json.dumps(data,ensure_ascii=False,separators=(",",":")).encode())
                calls += 1
                return data

            start = time.monotonic()
            inspected = await call("workspace","inspect",{"paths":["calc.py","test_calc.py"]},"stage-inspect")
            assert inspected["status"] == "ok", inspected
            digest = inspected["data"]["excerpts"][0]["sha256"]
            async def patch(body, rid):
                return await call("patch","apply",{"edits":{"calc.py":body},
                    "expected_hashes":{"calc.py":digest},"validation_profile":"unit"},rid,inspected["revision"])
            failed = await patch("def add(a, b):\n    return a * b\n","stage-failed")
            assert failed["status"] == "failed" and failed["data"]["rollback"] == "completed", failed
            success = await patch("def add(a, b):\n    return a + b\n","stage-fix")
            assert success["status"] == "ok", success
            print(json.dumps(dict(coding_calls=calls,request_body_bytes=request_bytes,
                response_body_bytes=response_bytes,elapsed_seconds=round(time.monotonic()-start,3),
                manual_interventions=0,completed=True)),flush=True)

            # Stage-only exercise of the new artifact route over actual STDIO transport.
            result = await call("execute","run",{"steps":[{"argv":["python3","-c",
                "print('token=stage-fake-secret '+ 'x'*500)"]}]},"stage-log",success["revision"])
            assert result["status"] == "ok" and result["artifacts"],result
            log = await call("inspect","artifact",{"id":result["artifacts"][0]["id"]},"stage-artifact")
            assert log["status"]=="ok" and "stage-fake-secret" not in log["data"]["content"],log
            assert "[REDACTED]" in log["data"]["content"] and "x"*500 in log["data"]["content"],log
            print("Stage STDIO: 8 tools, coding workflow, artifact retrieval/redaction: PASS",flush=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
