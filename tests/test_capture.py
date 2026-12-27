import tempfile
import unittest
from mcp_ssh.artifacts import ArtifactStore
from mcp_ssh.capture import LogCapture

class CaptureTests(unittest.TestCase):
    def test_split_secret(self):
        with tempfile.TemporaryDirectory() as root:
            store = ArtifactStore(root)
            c = LogCapture(store,"p","w",("secret123",),8)
            c.feed(0,b"secret")
            c.feed(0,b"123 hello")
            out,err,truncated,items,error = c.finish()
            self.assertTrue(truncated)
            self.assertFalse(error)
            self.assertNotIn("secret",out)
            self.assertEqual(len(items),1)
            self.assertNotIn(b"secret123",store.read("p","w",items[0]["id"])[0])
    def test_overflow(self):
        with tempfile.TemporaryDirectory() as root:
            store = ArtifactStore(root,quota=128,max_log=64)
            c = LogCapture(store,"p","w",("secret123",))
            c.feed(0,b"x"*60+b"secret123")
            out,_,truncated,items,error = c.finish()
            self.assertTrue(truncated)
            self.assertNotIn("secr",out)
            self.assertTrue(items[0]["truncated"])
    def test_quota_failure(self):
        with tempfile.TemporaryDirectory() as root:
            store = ArtifactStore(root,quota=8,max_log=8)
            store.save("other","w",b"12345678")
            c = LogCapture(store,"p","w")
            c.feed(0,b"hello")
            self.assertTrue(c.finish()[-1])
    def test_interrupted_secret(self):
        with tempfile.TemporaryDirectory() as root:
            store = ArtifactStore(root)
            c = LogCapture(store,"p","w",("secret123",))
            c.feed(0,b"secret")
            out,_,truncated,items,error = c.finish(interrupted=True)
            self.assertTrue(truncated)
            self.assertFalse(error)
            self.assertNotIn("secret",out)
            self.assertTrue(items[0]["truncated"])
            self.assertNotIn(b"secret",store.read("p","w",items[0]["id"])[0])
