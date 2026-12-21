"""Regression: real MCP discovery advertises and accepts the versioned envelope."""
import json
import unittest
from jsonschema import Draft202012Validator
from mcp.shared.memory import create_connected_server_and_client_session
from mcp_ssh.contracts import SCHEMA, validate_request
from mcp_ssh.router import build_mcp

class RecordingRouter:
    def call(self, principal, tool, request):
        validate_request(tool, request)
        return {"principal": principal, "tool": tool, "request": request}

class ToolDiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_and_wire_contract(self):
        cases = {
            "workspace": ("inspect", {}, False),
            "inspect": ("query", {"ranges":[{"path":"a.py","start_line":1,"end_line":2}]}, False),
            "execute": ("run", {"steps":[{"argv":["python3","-V"]}]}, True),
            "patch": ("apply", {"edits":{"a.py":"x=1"}, "expected_hashes":{"a.py":None}}, True),
            "validate": ("run", {"profile":"unit"}, True),
            "git": ("review", {}, False),
            "job": ("start", {"operation":"validate","payload":{"profile":"unit"}}, True),
            "checkpoint": ("load", {}, False),
        }
        async with create_connected_server_and_client_session(build_mcp(RecordingRouter(),"demo")) as client:
            found = {t.name:t for t in (await client.list_tools()).tools}
            self.assertEqual(set(found), set(cases))
            for name, (action,payload,mutate) in cases.items():
                with self.subTest(tool=name):
                    tool = found[name]
                    schema = tool.inputSchema["properties"]["request"]
                    self.assertEqual(schema["oneOf"], SCHEMA["$defs"][name]["oneOf"])
                    self.assertIn("workspace_id", tool.description)
                    request = dict(version="1.0",workspace_id="demo",request_id="r1",action=action,payload=payload)
                    if mutate:
                        request["expected_revision"] = "rev1"
                    validator = Draft202012Validator(tool.inputSchema)
                    self.assertTrue(validator.is_valid({"request":request}))
                    self.assertFalse(validator.is_valid({"request":dict(request,version="2.0")}))
                    self.assertFalse(validator.is_valid({"request":dict(request,unknown=True)}))
                    if mutate:
                        self.assertFalse(validator.is_valid({"request":{k:v for k,v in request.items() if k!="expected_revision"}}))
                    result = await client.call_tool(name, {"request":request})
                    self.assertFalse(result.isError, result)
                    self.assertEqual((result.structuredContent or json.loads(result.content[0].text))["request"], request)
