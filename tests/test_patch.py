import tempfile
import unittest
from pathlib import Path
from hashlib import sha256
from mcp_ssh.patch import apply_edits
from mcp_ssh.revision import snapshot
from mcp_ssh.batch import StepResult
from mcp_ssh.command_policy import CommandPolicy
from test_contract import request

class Backend:
    def run(self,*args):
        return StepResult("failed",1,1)

class PatchTests(unittest.TestCase):
    def test_edit_and_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/"a.py").write_text("old")
            payload={"edits":{"a.py":"new","b.py":"new"},"expected_hashes":{"a.py":sha256(b"old").hexdigest(),"b.py":None},"validation_profile":"test"}
            req=request("apply",payload,True)
            req["expected_revision"]=snapshot(root)
            policy=CommandPolicy(frozenset({"python"}),frozenset({"python3"}))
            result=apply_edits(root,req,policy,Backend(),{"test":[{"argv":["python3","-V"]}]})
            self.assertEqual(result["rollback"],"completed")
            self.assertEqual((root/"a.py").read_text(),"old")
            self.assertFalse((root/"b.py").exists())
            del payload["validation_profile"]
            self.assertEqual(apply_edits(root,req,policy,Backend(),{})["status"],"ok")
            self.assertEqual((root/"a.py").read_text(),"new")

    def test_patch_validation_evidence(self):
        from mcp_ssh.changes import ChangeService
        from mcp_ssh.registry import Registry, Workspace
        from mcp_ssh.replay import ReplayLedger

        class SuccessBackend:
            def run(self, *args):
                return StepResult("ok", 0, 1)

        with tempfile.TemporaryDirectory() as d:
            base=Path(d)
            root=base/"work"
            root.mkdir()
            state=base/"state"
            state.mkdir(mode=0o700)
            policy=CommandPolicy(frozenset({"python"}),frozenset({"python3"}))
            ledger=ReplayLedger(state)
            registry=Registry({"demo":Workspace(root,frozenset({"p"}),policy)})
            backend=SuccessBackend()
            service=ChangeService(registry,ledger,state,lambda *args:backend,
                                  {"demo":{"unit":[{"argv":["python3","-V"]}]}})
            payload={"edits":{"a.py":"new"},"expected_hashes":{"a.py":None}}
            req=dict(request("apply",payload,True),expected_revision=snapshot(root))
            result=service.run("p","patch",req)
            self.assertEqual(result["status"],"ok")
            self.assertFalse(ledger.validated("p","demo",result["revision"]))
            payload={"edits":{"a.py":"validated"},"expected_hashes":{"a.py":sha256(b"new").hexdigest()},"validation_profile":"unit"}
            req=dict(request("apply",payload,True),request_id="r2",expected_revision=snapshot(root))
            result=service.run("p","patch",req)
            self.assertEqual(result["status"],"ok")
            self.assertTrue(ledger.validated("p","demo",result["revision"]))
            self.assertFalse(ledger.validated("other","demo",result["revision"]))
            self.assertEqual(service.run("p","patch",req),result)
            backend=Backend()
            payload={"edits":{"a.py":"failed"},"expected_hashes":{"a.py":sha256(b"validated").hexdigest()},"validation_profile":"unit"}
            req=dict(request("apply",payload,True),request_id="r3",expected_revision=snapshot(root))
            result=service.run("p","patch",req)
            self.assertEqual(result["status"],"failed")
            self.assertEqual((root/"a.py").read_text(),"validated")
