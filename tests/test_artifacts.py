import tempfile
import unittest
from mcp_ssh.artifacts import ArtifactStore, ArtifactQuota

class ArtifactTests(unittest.TestCase):
    def test_scope_and_redaction(self):
        with tempfile.TemporaryDirectory() as root:
            store=ArtifactStore(root)
            item=store.save("a","w",b"token=abc other xyz",secrets=("xyz",))
            body,_,_=store.read("a","w",item["id"])
            self.assertNotIn(b"abc",body)
            self.assertNotIn(b"xyz",body)
            for p,w in (("b","w"),("a","v")):
                with self.assertRaises(PermissionError):
                    store.read(p,w,item["id"])
    def test_quota_and_pagination(self):
        with tempfile.TemporaryDirectory() as root:
            store=ArtifactStore(root,quota=12,max_log=8)
            item=store.save("a","w",b"123456789")
            self.assertTrue(item["truncated"])
            self.assertEqual(store.read("a","w",item["id"],0,4),(b"1234",4,True))
            self.assertEqual(store.read("a","w",item["id"],4,4),(b"5678",None,True))
            with self.assertRaises(ArtifactQuota):
                store.save("a","w",b"12345")
    def test_redact_before_clipping(self):
        with tempfile.TemporaryDirectory() as root:
            store=ArtifactStore(root,quota=64,max_log=8)
            item=store.save("a","w",b"abc secret123",secrets=("secret123",))
            self.assertNotIn(b"secr",store.read("a","w",item["id"])[0])

    def test_router_artifact_scope_and_pages(self):
        from pathlib import Path
        from mcp_ssh.router import Router
        from mcp_ssh.registry import Registry, Workspace
        from mcp_ssh.command_policy import CommandPolicy
        with tempfile.TemporaryDirectory() as root:
            state=Path(root)/"state"; state.mkdir(mode=0o700)
            workspace=Path(root)/"work"; workspace.mkdir()
            policy=CommandPolicy(frozenset(),frozenset())
            registry=Registry({"w":Workspace(workspace,frozenset({"a","b"}),policy)})
            store=ArtifactStore(state)
            item=store.save("a","w","abcéxyz".encode())
            router=Router(None,None,None,artifact_store=store,registry=registry)
            req=dict(version="1.0",workspace_id="w",request_id="read",action="artifact",
                     payload={"id":item["id"],"limit":4})
            first=router.call("a","inspect",req)
            self.assertEqual(first["data"]["content"],"abc")
            self.assertEqual(first["data"]["next_offset"],3)
            req["payload"]["offset"]=3
            second=router.call("a","inspect",req)
            self.assertEqual(second["data"]["content"],"éxy")
            req["payload"]["offset"]=second["data"]["next_offset"]
            self.assertEqual(router.call("a","inspect",req)["data"]["content"],"z")
            self.assertEqual(router.call("b","inspect",req)["status"],"denied")
            self.assertEqual(router.call("a","inspect",dict(req,workspace_id="unknown"))["status"],"denied")
