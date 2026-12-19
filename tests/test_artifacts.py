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
