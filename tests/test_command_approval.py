import json
import tempfile
import unittest
from pathlib import Path
from mcp import types
from mcp.shared.memory import create_connected_server_and_client_session
from mcp_ssh.command_approval import CommandApproval
from mcp_ssh.command_policy import CommandPolicy, PolicyDenied
from mcp_ssh.registry import Registry, Workspace
from mcp_ssh.replay import ReplayLedger
from mcp_ssh.router import Router, build_mcp
from mcp_ssh.dispatcher import Dispatcher
from mcp_ssh.revision import snapshot
from mcp_ssh.batch import StepResult


class CommandApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def test_elicitation_persistence_isolation_and_decline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("one", "two", "ledger", "locks"):
                (root/name).mkdir(mode=0o700)
            policy = CommandPolicy(frozenset({"inspection"}), frozenset({"ls"}))
            registry = Registry({name:Workspace(root/name,frozenset({"owner"}),policy) for name in ("one","two")})
            ledger = ReplayLedger(root/"ledger")
            approval = CommandApproval(registry,ledger,"v1")
            calls, prompts = [], []
            class Backend:
                def run(self, argv, *args):
                    calls.append(argv)
                    return StepResult("ok",0,1)
            dispatcher = Dispatcher(registry,ledger,root/"locks",lambda *args:Backend(),approval)
            router = Router(None,dispatcher,None,command_approval=approval)
            async def elicit(ctx, params):
                prompts.append(params.message)
                return types.ElicitResult(action="accept",content={"allow":len(prompts)==1})
            async with create_connected_server_and_client_session(build_mcp(router,"owner"),elicitation_callback=elicit) as client:
                async def call(action, alias, payload, rid):
                    req=dict(version="1.0",workspace_id=alias,request_id=rid,action=action,payload=payload)
                    if action=="run":
                        req["expected_revision"]=snapshot(root/alias)
                    res=await client.call_tool("execute",{"request":req})
                    self.assertFalse(res.isError,res)
                    return res.structuredContent or json.loads(res.content[0].text)
                run={"steps":[{"argv":["pwd"]}]}
                self.assertEqual((await call("run","one",run,"r1"))["summary"],"COMMAND_APPROVAL_REQUIRED")
                self.assertEqual(calls,[])
                self.assertEqual((await call("authorize","one",{"commands":["pwd"]},"r2"))["status"],"ok")
                self.assertEqual((await call("authorize","one",{"commands":["pwd"]},"r3"))["status"],"ok")
                self.assertEqual(len(prompts),1)
                self.assertEqual((await call("run","one",run,"r4"))["status"],"ok")
                self.assertEqual((await call("authorize","two",{"commands":["pwd"]},"r5"))["summary"],"USER_APPROVAL_DECLINED")
                self.assertEqual((await call("run","two",run,"r6"))["status"],"denied")
                self.assertEqual((await call("authorize","one",{"commands":["sudo"]},"r7"))["status"],"denied")
                self.assertEqual(len(calls),1)
            new = CommandApproval(registry,ReplayLedger(root/"ledger"),"v1")
            self.assertEqual(new.policy("owner","one",registry.authorize("owner","one")).check(["pwd"]),("pwd",))
            for epoch in (None,"v2"):
                with self.assertRaises(PolicyDenied):
                    CommandApproval(registry,ledger,epoch).policy("owner","one",registry.authorize("owner","one")).check(["pwd"])
