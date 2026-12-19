import tempfile
import unittest
from pathlib import Path
from mcp_ssh.revision import snapshot
from mcp_ssh.resources import ResourceUnavailable

class RevisionTests(unittest.TestCase):
    def test_changes(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)
            (p/".git").mkdir()
            (p/".git/index").write_bytes(b"a")
            (p/"source.py").write_text("x=1")
            first=snapshot(p)
            self.assertEqual(first,snapshot(p))
            (p/"source.py").write_text("x=2")
            second=snapshot(p)
            self.assertNotEqual(first,second)
            (p/".git/index").write_bytes(b"b")
            self.assertNotEqual(second,snapshot(p))
    def test_limits(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root)/"file").write_bytes(b"abc")
            with self.assertRaises(ResourceUnavailable):
                snapshot(root,max_bytes=2)
    def test_symlink_not_followed(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root)/"link").symlink_to("/dev/zero")
            self.assertEqual(snapshot(root),snapshot(root))
