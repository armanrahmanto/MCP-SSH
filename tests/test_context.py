import tempfile
import unittest
from pathlib import Path
from mcp_ssh.context import ContextService
from mcp_ssh.registry import Registry,Workspace
from mcp_ssh.command_policy import CommandPolicy
from test_contract import request

class ContextTests(unittest.TestCase):
    def test_context(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/"work"
            root.mkdir()
            locks=root.parent/"locks"
            locks.mkdir(mode=0o700)
            for name,body in {"AGENTS.md":"rules","PROJECT_STATE.md":"state","a.py":"foo = 1"}.items():
                (root/name).write_text(body)
            registry=Registry({"demo":Workspace(root,frozenset({"p"}),CommandPolicy(frozenset(),frozenset()))})
            service=ContextService(registry,locks)
            req=request("inspect",{"paths":["a.py"],"queries":["foo"]})
            result=service.run("p","workspace",req)
            self.assertEqual(result["status"],"ok")
            self.assertEqual(len(result["data"]["rules"]),2)
            self.assertEqual(len(result["data"]["excerpts"]),2)
            from hashlib import sha256
            self.assertEqual({item["sha256"] for item in result["data"]["excerpts"]},
                             {sha256(b"foo = 1").hexdigest()})
            self.assertTrue(result["revision"])
            self.assertEqual(service.run("other","workspace",req)["status"],"denied")
