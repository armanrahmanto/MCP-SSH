import unittest
from mcp_ssh.contracts import validate_request, validate_response, ContractError
from test_contract import request

class SemanticTests(unittest.TestCase):
    def test_all_actions(self):
        patch = {"diff": "diff", "expected_hashes": {"a": None}}
        execute = {"steps": [{"argv": ["ls"]}]}
        cases = [
            ("workspace","inspect",{},False),
            ("workspace","register",{"approved_repo_id":"r","registry_revision":"v"},False),
            ("workspace","clone",{"approved_repo_id":"r"},True),
            ("inspect","query",{"ranges":[{"path":"a","start_line":1,"end_line":2}]},False),
            ("patch","apply",patch,True), ("patch","dry_run",patch,False),
            ("execute","run",execute,True), ("validate","run",{"profile":"unit"},True),
            ("git","review",{},False), ("git","branch",{"name":"dev"},True),
            ("git","commit",{"message":"fix","review_id":"r"},True),
            ("git","push",{"review_id":"r","expected_remote_head":"abc"},True),
            ("git","publish",{"review_id":"r","expected_remote_head":"abc","message":"fix"},True),
            ("job","start",{"operation":"execute","payload":execute},True),
            ("job","start",{"operation":"validate","payload":{"profile":"unit"}},True),
            ("job","status",{"job_id":"j"},False), ("job","result",{"job_id":"j"},False),
            ("job","cancel",{"job_id":"j"},True),
            ("checkpoint","save",{"milestone":"M1","task":"t","evidence":[],"next_action":"n","blockers":[]},True),
            ("checkpoint","load",{},False),
        ]
        for tool, action, payload, mut in cases:
            with self.subTest(tool=tool, action=action):
                req = request(action,payload,mut)
                validate_request(tool,req)
                with self.assertRaises(ContractError):
                    validate_request(tool,dict(req,payload=dict(payload,unknown=True)))
    def test_reversed_range(self):
        with self.assertRaises(ContractError):
            validate_request("inspect",request("query",{"ranges":[{"path":"a","start_line":3,"end_line":2}]}))
    def test_nul_nested(self):
        for tool, action, payload in [
            ("execute","run",{"steps":[{"argv":["ls","\x00"]}]}),
            ("job","start",{"operation":"execute","payload":{"steps":[{"argv":["ls","\x00"]}]}}),
        ]:
            with self.assertRaises(ContractError):
                validate_request(tool,request(action,payload,True))
    def test_request_limit(self):
        with self.assertRaises(ContractError):
            validate_request("inspect",request("query",{"text":["x"*262144]}))
    def test_path_control(self):
        with self.assertRaises(ContractError):
            validate_request("workspace",request("inspect",{"paths":["a\x00b"]}))
    def test_response_limits(self):
        r = dict(version="1.0",request_id="r1",status="ok",revision=None,summary="",diagnostics=[],artifacts=[],truncated=False,next_action=None,data={},cursor=None)
        validate_response(r)
        for change in ({"summary":"x"*32768},{"truncated":True}):
            with self.assertRaises(ContractError):
                validate_response(dict(r,**change))
        validate_response(dict(r,truncated=True,cursor="next"))
