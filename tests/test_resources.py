import tempfile
import unittest
from pathlib import Path
from mcp_ssh.resources import Limits, CgroupGuard, ResourceUnavailable

class ResourceTests(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(Limits().memory_bytes,512*1024*1024)
        self.assertEqual(Limits().cpu_percent,50)
    def test_bounds(self):
        for args in ({"memory_bytes":0},{"pids":65},{"cpu_percent":51}):
            with self.assertRaises(ValueError):
                Limits(**args)
    def test_missing_controllers(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root)/"cgroup.subtree_control").write_text("cpu")
            with self.assertRaises(ResourceUnavailable):
                with CgroupGuard(root):
                    self.fail("must not enter")
    def test_inactive_launcher(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(ResourceUnavailable):
                CgroupGuard(root).launcher_args(["/bin/true"])
