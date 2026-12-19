import os
import shutil
from mcp_ssh.resources import ResourceUnavailable
import subprocess
import tempfile
import unittest
from pathlib import Path
from mcp_ssh.sandbox import BubblewrapBackend, SandboxUnavailable

BWRAP = shutil.which("bwrap")
DELEGATED = os.environ.get("MCP_TEST_CGROUP")
def supported():
    if not BWRAP or not DELEGATED:
        return False
    with tempfile.TemporaryDirectory() as root:
        try:
            return BubblewrapBackend(root, executable=BWRAP, delegated_root=DELEGATED).run(("true",), ".", 5).status == "ok"
        except (OSError, ValueError, SandboxUnavailable, ResourceUnavailable):
            return False

class SandboxConfigTests(unittest.TestCase):
    def test_guard_required(self):
        with tempfile.TemporaryDirectory() as root:
            backend = BubblewrapBackend(root, executable="/bin/true")
            with self.assertRaises(ResourceUnavailable):
                backend.run(("true",), ".", 1)

    def test_missing_backend(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(SandboxUnavailable):
                BubblewrapBackend(root, executable="/nonexistent/bwrap")
    def test_command(self):
        with tempfile.TemporaryDirectory() as root:
            backend = BubblewrapBackend(root, executable="/bin/true")
            cmd = backend.command(("python3","-V"),".")
            self.assertIn("--unshare-all",cmd)
            self.assertIn("--clearenv",cmd)
            self.assertNotIn("--share-net",cmd)
            self.assertEqual(cmd[-3:],["--","python3","-V"])
            with self.assertRaises(ValueError):
                backend.command(("ls",),"..")

@unittest.skipUnless(supported(), "bubblewrap namespaces unavailable")
class SandboxRuntimeTests(unittest.TestCase):
    def test_runtime(self):
        with tempfile.TemporaryDirectory() as root:
            backend = BubblewrapBackend(root, executable=BWRAP, output_limit=128, delegated_root=DELEGATED)
            result = backend.run(("python3","-c","print('x'*1000)"),".",5)
            self.assertEqual(result.status,"ok")
            self.assertTrue(result.truncated)
            self.assertEqual(len(result.stdout),128)
            result = backend.run(("python3","-c","import time; time.sleep(10)"),".",0.2)
            self.assertEqual(result.status,"timeout")
            result = backend.run(("python3","-c","import os; assert not os.path.exists('/etc/passwd')"),".",5)
            self.assertEqual(result.status,"ok")
