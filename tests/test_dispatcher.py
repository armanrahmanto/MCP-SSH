import tempfile
import unittest
from pathlib import Path
from mcp_ssh.dispatcher import Dispatcher
from mcp_ssh.registry import Registry,Workspace
from mcp_ssh.replay import ReplayLedger
from mcp_ssh.revision import snapshot
from mcp_ssh.command_policy import CommandPolicy
from mcp_ssh.batch import StepResult
from test_contract import request

class DispatcherTests(unittest.TestCase):
    def test_authorization_revision_replay(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)
            for name in ("work","ledger","locks"):
                (p/name).mkdir(mode=0o700)
            work=p/"work"
            calls=[]
            class Backend:
                def run(self,argv,cwd,timeout_s):
                    calls.append(argv)
                    (work/"result").write_text("done")
                    return StepResult("ok",0,1)
            registry=Registry({"demo":Workspace(work,frozenset({"p"}),CommandPolicy(frozenset({"inspection"}),frozenset({"ls"})))})
            d=Dispatcher(registry,ReplayLedger(p/"ledger"),p/"locks",lambda *args:Backend())
            req=request("run",{"steps":[{"argv":["ls"]}]},True)
            self.assertEqual(d.execute("other",req)["status"],"denied")
            self.assertEqual(d.execute("p",req)["status"],"conflict")
            req.update(request_id="r2",expected_revision=snapshot(work))
            first=d.execute("p",req)
            self.assertEqual(first["status"],"ok")
            self.assertEqual(d.execute("p",req),first)
            self.assertEqual(len(calls),1)
            self.assertEqual(d.execute("p",{**req,"request_id":"r3"})["status"],"conflict")

    def test_uncertain_execution(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)
            for name in ("work","ledger","locks"):
                (p/name).mkdir(mode=0o700)
            work=p/"work"
            calls=[]
            class Backend:
                def run(self,*args):
                    calls.append(1)
                    raise RuntimeError("private detail")
            registry=Registry({"demo":Workspace(work,frozenset({"p"}),CommandPolicy(frozenset({"inspection"}),frozenset({"ls"})))})
            d=Dispatcher(registry,ReplayLedger(p/"ledger"),p/"locks",lambda *args:Backend())
            req=request("run",{"steps":[{"argv":["ls"]}]},True)
            req["expected_revision"]=snapshot(work)
            result=d.execute("p",req)
            self.assertEqual(result["status"],"partial")
            self.assertNotIn("private detail",str(result))
            self.assertEqual(d.execute("p",req)["status"],"conflict")
            self.assertEqual(len(calls),1)
    def test_missing_artifact(self):
        from mcp_ssh.dispatcher import envelope
        req=request("run",{"steps":[{"argv":["ls"]}]},True)
        result=envelope(req,"failed",truncated=True)
        self.assertEqual(result["status"],"partial")
        self.assertEqual(result["diagnostics"][-1]["code"],"LOG_UNAVAILABLE")
