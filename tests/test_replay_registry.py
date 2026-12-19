import tempfile
import unittest
from pathlib import Path
from mcp_ssh.replay import ReplayLedger, ReplayConflict
from mcp_ssh.registry import Registry, Workspace
from mcp_ssh.command_policy import CommandPolicy

class ReplayTests(unittest.TestCase):
    def test_replay_and_restart(self):
        with tempfile.TemporaryDirectory() as root:
            req={"workspace_id":"w","request_id":"r","payload":{"x":1}}
            ledger=ReplayLedger(root)
            self.assertIsNone(ledger.reserve("p","execute",req))
            with self.assertRaises(ReplayConflict):
                ReplayLedger(root).reserve("p","execute",req)
            ledger.finish("p","execute",req,{"status":"ok"})
            self.assertEqual(ReplayLedger(root).reserve("p","execute",req),{"status":"ok"})
            with self.assertRaises(ReplayConflict):
                ledger.reserve("p","execute",{**req,"payload":{"x":2}})
            self.assertIsNone(ledger.reserve("other","execute",req))
    def test_registry(self):
        with tempfile.TemporaryDirectory() as root:
            policy=CommandPolicy(frozenset(),frozenset())
            w=Workspace(Path(root),frozenset({"p"}),policy)
            registry=Registry({"w":w})
            self.assertEqual(registry.authorize("p","w").root,Path(root).resolve())
            with self.assertRaises(PermissionError):
                registry.authorize("other","w")
            with self.assertRaises(ValueError):
                Registry({"w":w,"alias":w})

    def test_capacity_preserves_replay(self):
        with tempfile.TemporaryDirectory() as root:
            ledger=ReplayLedger(root,max_requests=1)
            req={"workspace_id":"w","request_id":"r"}
            ledger.reserve("p","execute",req)
            ledger.finish("p","execute",req,{"status":"ok"})
            with self.assertRaises(ReplayConflict):
                ledger.reserve("p","execute",{**req,"request_id":"new"})
            self.assertEqual(ledger.reserve("p","execute",req),{"status":"ok"})
