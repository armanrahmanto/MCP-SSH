import tempfile
import unittest
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock
from mcp_ssh.git_service import GitService
from mcp_ssh.git_adapter import GitAdapter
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
            self.assertIsNone(result["data"]["dirty"])
            self.assertIsNone(result["data"]["head"])
            self.assertEqual(len(result["data"]["rules"]),2)
            self.assertEqual(len(result["data"]["excerpts"]),2)
            from hashlib import sha256
            self.assertEqual({item["sha256"] for item in result["data"]["excerpts"]},
                             {sha256(b"foo = 1").hexdigest()})
            self.assertTrue(result["revision"])
            self.assertEqual(service.run("other","workspace",req)["status"],"denied")

    def test_git_status_matches_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/"work"
            root.mkdir()
            locks=root.parent/"locks"
            locks.mkdir(mode=0o700)
            def git(*args):
                return subprocess.check_output(("git",*args),cwd=root,text=True)
            git("init","-q")
            (root/"a.py").write_text("x=1")
            git("add","a.py")
            git("-c","user.name=Test","-c","user.email=test@localhost","commit","-qm","initial")
            class LocalBackend:
                def run(self,argv,cwd,timeout):
                    p=subprocess.run(argv,cwd=root,capture_output=True,text=True,timeout=timeout)
                    return SimpleNamespace(status="ok" if p.returncode==0 else "failed",
                                           exit_code=p.returncode,stdout=p.stdout,
                                           truncated=False,log_error=False)
            adapter=GitAdapter(LocalBackend())
            factory=Mock(return_value=adapter)
            policy=CommandPolicy(frozenset({"git_read"}),frozenset({"git"}))
            registry=Registry({"demo":Workspace(root,frozenset({"p"}),policy)})
            context=ContextService(registry,locks,factory)
            service=GitService(registry,None,locks,factory,None)
            req=request("inspect",{"include_rules":False})
            for expected in (False,True):
                if expected:
                    (root/"new.py").write_text("untracked")
                with self.subTest(dirty=expected):
                    actual=context.run("p","workspace",req)
                    direct=service.run("p","git",request("status",{}))
                    self.assertEqual(actual["status"],"ok")
                    self.assertEqual(direct["status"],"ok")
                    self.assertIs(actual["data"]["dirty"],expected)
                    self.assertEqual(actual["data"]["dirty"],direct["data"]["dirty"])
                    self.assertEqual(actual["data"]["head"],direct["data"]["head"])
                    self.assertEqual(actual["revision"],direct["revision"])
            factory.side_effect=RuntimeError("unavailable")
            actual=context.run("p","workspace",req)
            self.assertEqual(actual["status"],"ok")
            self.assertIsNone(actual["data"]["head"])
            self.assertIsNone(actual["data"]["dirty"])
            self.assertEqual(actual["diagnostics"][0]["code"],"GIT_STATUS_UNAVAILABLE")
            factory.reset_mock()
            denied_registry=Registry({"demo":Workspace(root,frozenset({"p"}),CommandPolicy(frozenset(),frozenset()))})
            actual=ContextService(denied_registry,locks,factory).run("p","workspace",req)
            self.assertIsNone(actual["data"]["dirty"])
            factory.assert_not_called()
            self.assertEqual(context.run("other","workspace",req)["status"],"denied")
            factory.assert_not_called()
