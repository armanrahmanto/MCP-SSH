import tempfile
import unittest
from pathlib import Path
from mcp_ssh.disk_guard import execution_lock, check_volume
from mcp_ssh.resources import ResourceUnavailable

class DiskGuardTests(unittest.TestCase):
    def test_lock_contention_and_release(self):
        with tempfile.TemporaryDirectory() as root:
            with execution_lock(root):
                with self.assertRaises(ResourceUnavailable):
                    with execution_lock(root):
                        self.fail("duplicate execution")
            with execution_lock(root):
                pass
    def test_symlink_lock(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root)/"execution.lock").symlink_to("/dev/null")
            with self.assertRaises(OSError):
                with execution_lock(root):
                    self.fail("symlink accepted")
    def test_unbounded_workspace(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(ResourceUnavailable):
                check_volume(root)
