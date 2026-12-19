import json
import unittest
from pathlib import Path
from jsonschema import Draft202012Validator

SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "schemas/protocol.json").read_text())
def validator(tool):
    return Draft202012Validator({"$schema": SCHEMA["$schema"], "$defs": SCHEMA["$defs"], "$ref": "#/$defs/" + tool})

def request(action, payload, mutate=False):
    result = dict(version="1.0", workspace_id="demo", request_id="r1", action=action, payload=payload)
    if mutate:
        result["expected_revision"] = "rev1"
    return result

class ContractTests(unittest.TestCase):
    def test_schema(self):
        Draft202012Validator.check_schema(SCHEMA)
    def test_tools(self):
        cases = [
            ("workspace", "inspect", {}, False),
            ("inspect", "query", {"symbols": ["foo"]}, False),
            ("patch", "apply", {"diff": "diff", "expected_hashes": {"a.py": None}}, True),
            ("execute", "run", {"steps": [{"argv": ["python", "test.py"]}]}, True),
            ("validate", "run", {"profile": "unit"}, True),
            ("git", "publish", {"review_id": "r1", "message": "fix", "expected_remote_head": "abc"}, True),
            ("job", "start", {"operation": "validate", "payload": {"profile": "unit"}}, True),
            ("checkpoint", "save", {"milestone": "M1", "task": "test", "evidence": [], "next_action": "M2", "blockers": []}, True),
        ]
        for tool, action, payload, mutate in cases:
            with self.subTest(tool=tool):
                v = validator(tool)
                req = request(action, payload, mutate)
                self.assertTrue(v.is_valid(req))
                self.assertFalse(v.is_valid(dict(req, version="2.0")))
                self.assertFalse(v.is_valid(dict(req, unknown=True)))
                if mutate:
                    req.pop("expected_revision")
                    self.assertFalse(v.is_valid(req))
    def test_execute_limits(self):
        v = validator("execute")
        for steps in ([], [{"argv": ["ls"]}]*21, [{"argv": []}], [{"argv": ["ls"], "timeout_s": 301}], [{"argv": ["ls"], "cwd": "../outside"}]):
            with self.subTest(steps=steps):
                self.assertFalse(v.is_valid(request("run", {"steps": steps}, True)))
    def test_job_payload(self):
        self.assertFalse(validator("job").is_valid(request("start", {"operation": "validate", "payload": {"steps": [{"argv": ["ls"]}]}}, True)))
    def test_response(self):
        response = dict(version="1.0", request_id="r1", status="partial", revision=None, summary="push failed", diagnostics=[], artifacts=[], truncated=False, next_action=None, data={}, cursor=None)
        self.assertTrue(validator("response").is_valid(response))
        self.assertFalse(validator("response").is_valid(dict(response, status="success")))

if __name__ == "__main__":
    unittest.main()
