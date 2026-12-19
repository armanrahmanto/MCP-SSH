import unittest
from jsonschema import Draft202012Validator
from mcp_ssh.contracts import ContractError, SCHEMA
from mcp_ssh.response_data import SCHEMAS, validate_action_response

def response(data, status="ok"):
    return dict(version="1.0",request_id="r1",status=status,revision=None,summary="",diagnostics=[],artifacts=[],truncated=False,next_action=None,data=data,cursor=None)

class ResponseDataTests(unittest.TestCase):
    def test_schema_coverage(self):
        for tool, actions in SCHEMAS.items():
            expected = {s["properties"]["action"]["const"] for s in SCHEMA["$defs"][tool]["oneOf"]}
            self.assertEqual(set(actions),expected)
            for schema in actions.values():
                Draft202012Validator.check_schema(schema)
        self.assertEqual(set(SCHEMAS),set(SCHEMA["$defs"])-{"response"})
    def test_execute(self):
        step = dict(index=0,status="ok",exit_code=0,duration_ms=1,stdout="",stderr="",truncated=False)
        validate_action_response("execute","run",response({"steps":[step]}))
        for data in ({}, {"steps":[dict(step,exit_code=1)]}, {"steps":[dict(step,status="skipped")]}):
            with self.assertRaises(ContractError):
                validate_action_response("execute","run",response(data))
        validate_action_response("execute","run",response({"job_id":"j"},"accepted"))
        with self.assertRaises(ContractError):
            validate_action_response("execute","run",response({},"accepted"))
    def test_publish(self):
        validate_action_response("git","publish",response({"committed":True,"pushed":False},"partial"))
        with self.assertRaises(ContractError):
            validate_action_response("git","publish",response({"committed":True,"pushed":False}))
    def test_failure(self):
        validate_action_response("patch","apply",response({},"denied"))
        with self.assertRaises(ContractError):
            validate_action_response("patch","apply",response({"changed_paths":[],"rollback":"failed"}))
