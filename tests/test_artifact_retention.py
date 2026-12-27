import tempfile
import unittest
from pathlib import Path
from mcp_ssh.artifacts import ArtifactStore, ArtifactQuota

class ArtifactRetentionTests(unittest.TestCase):
    def test_scope_and_quota(self):
        with tempfile.TemporaryDirectory() as d:
            store = ArtifactStore(Path(d), quota=100, max_log=60)
            other = store.save("other", "w", b"x"*40)
            old = store.save("p", "w", b"a"*40)
            new = store.save("p", "w", b"b"*50)
            with self.assertRaises(PermissionError):
                store.read("p", "w", old["id"])
            self.assertEqual(store.read("other", "w", other["id"])[0], b"x"*40)
            self.assertEqual(store.read("p", "w", new["id"])[0], b"b"*50)
            with self.assertRaises(ArtifactQuota):
                store.save("third", "w", b"c"*20)
            self.assertEqual(store.read("p", "w", new["id"])[0], b"b"*50)
