import tempfile
import unittest
from pathlib import Path
from hashlib import sha256
from mcp_ssh.batch import StepResult
from mcp_ssh.changes import ChangeService
from mcp_ssh.command_policy import CommandPolicy
from mcp_ssh.context import ContextService
from mcp_ssh.contracts import ContractError, validate_request
from mcp_ssh.dispatcher import Dispatcher
from mcp_ssh.registry import Registry, Workspace
from mcp_ssh.replay import ReplayLedger
from mcp_ssh.resources import ResourceUnavailable
from mcp_ssh.revision import snapshot
from mcp_ssh.sandbox import BubblewrapBackend
from test_contract import request

class UsabilityTests(unittest.TestCase):
    def test_prewrite_rejections_are_replayable(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"work"
            state=Path(d)/"state"
            root.mkdir()
            state.mkdir(mode=0o700)
            (root/"a.py").write_text("old")
            policy=CommandPolicy(frozenset({"python"}),frozenset({"python3"}))
            registry=Registry({"demo":Workspace(root,frozenset({"p"}),policy)})
            ledger=ReplayLedger(state)
            revision=snapshot(root)
            class Backend:
                def run(self,*args):
                    raise AssertionError("preflight must not execute")
            service=ChangeService(registry,ledger,state,lambda *a:Backend(),{})
            cases=[
                ({"diff":"not implemented","expected_hashes":{"a.py":None}},"UNIFIED_DIFF_UNAVAILABLE"),
                ({"edits":{"a.py":"new"},"expected_hashes":{"b.py":None}},"HASH_PATH_MISMATCH"),
                ({"edits":{".env":"x"},"expected_hashes":{".env":None}},"PROTECTED_PATH"),
                ({"edits":{"new/a.py":"new"},"expected_hashes":{"new/a.py":None}},"PATH_UNAVAILABLE"),
                ({"edits":{"a.py":"new"},"expected_hashes":{"a.py":None}},"HASH_MISMATCH"),
                ({"edits":{"a.py":"new"},"expected_hashes":{"a.py":None},"validation_profile":"missing"},"UNKNOWN_VALIDATION_PROFILE"),
            ]
            for i,(payload,code) in enumerate(cases):
                req=dict(request("apply",payload,True),expected_revision=revision,request_id=f"r{i}")
                result=service.run("p","patch",req)
                self.assertEqual(result["summary"],code)
                self.assertEqual(service.run("p","patch",req),result)
                self.assertEqual(snapshot(root),revision)
            validation=dict(request("run",{"profile":"missing"},True),expected_revision=revision,request_id="validate")
            result=service.run("p","validate",validation)
            self.assertEqual(result["summary"],"UNKNOWN_VALIDATION_PROFILE")
            self.assertEqual(service.run("p","validate",validation),result)
            # A corrected, new request can proceed without operator reconciliation.
            req=dict(request("apply",{"edits":{"a.py":"new"},"expected_hashes":{"a.py":sha256(b"old").hexdigest()}},True),
                     expected_revision=revision,request_id="corrected")
            self.assertEqual(service.run("p","patch",req)["status"],"ok")
            self.assertEqual((root/"a.py").read_text(),"new")

    def test_backend_preflight_failure_not_uncertain_execution(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"work"
            state=Path(d)/"state"
            root.mkdir()
            state.mkdir(mode=0o700)
            registry=Registry({"demo":Workspace(root,frozenset({"p"}),CommandPolicy(frozenset({"inspection"}),frozenset({"ls"})))})
            def unavailable(*a):
                raise ResourceUnavailable("private path")
            service=Dispatcher(registry,ReplayLedger(state),state,unavailable)
            req=dict(request("run",{"steps":[{"argv":["ls"]}]},True),expected_revision=snapshot(root))
            result=service.execute("p",req)
            self.assertEqual(result["summary"],"BACKEND_UNAVAILABLE")
            self.assertNotIn("private path",str(result))
            self.assertEqual(service.execute("p",req),result)

    def test_context_optional_rules_and_budget(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"work"
            root.mkdir()
            locks=Path(d)/"locks"
            locks.mkdir(mode=0o700)
            (root/"AGENTS.md").write_text("rules")
            (root/"a.py").write_text("x")
            (root/"big.py").write_text("x"*15000)
            registry=Registry({"demo":Workspace(root,frozenset({"p"}),CommandPolicy(frozenset(),frozenset()))})
            service=ContextService(registry,locks)
            ok=service.run("p","workspace",request("inspect",{"paths":["a.py"]}))
            self.assertEqual(ok["status"],"ok")
            self.assertEqual(ok["diagnostics"][0]["code"],"OPTIONAL_RULE_MISSING")
            partial=service.run("p","workspace",request("inspect",{"paths":["big.py","a.py"]}))
            self.assertEqual(partial["status"],"partial")
            self.assertEqual(partial["revision"],ok["revision"])
            self.assertEqual(partial["data"]["excerpts"][0]["path"],"a.py")

    def test_git_read_optional_locks_and_safe_schema_feedback(self):
        with tempfile.TemporaryDirectory() as d:
            cmd=BubblewrapBackend(d,executable="/bin/true").command(("git","status"),".")
            idx=cmd.index("GIT_OPTIONAL_LOCKS")
            self.assertEqual(cmd[idx-1:idx+2],["--setenv","GIT_OPTIONAL_LOCKS","0"])
        with self.assertRaisesRegex(ContractError,"missing expected_revision"):
            validate_request("execute",request("run",{"steps":[{"argv":["ls"]}]}))
        with self.assertRaisesRegex(ContractError,"payload missing steps"):
            validate_request("execute",request("run",{},True))
