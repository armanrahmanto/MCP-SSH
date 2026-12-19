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
REQUIRED = os.environ.get("MCP_REQUIRE_RUNTIME") == "1"
VOLUME = os.environ.get("MCP_TEST_VOLUME")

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

@unittest.skipUnless(REQUIRED, "runtime gate not requested")
class SandboxRuntimeTests(unittest.TestCase):
    def test_runtime(self):
        from mcp_ssh.disk_guard import check_volume
        from mcp_ssh.artifacts import ArtifactStore
        self.assertTrue(BWRAP and DELEGATED and VOLUME,"runtime prerequisites missing")
        root=Path(VOLUME).resolve(strict=True)
        check_volume(root)
        self.assertFalse(any(root.iterdir()),"dedicated empty test volume required")
        with tempfile.TemporaryDirectory() as state:
            backend=BubblewrapBackend(root,executable=BWRAP,output_limit=128,delegated_root=DELEGATED,
                lock_directory=state,artifact_store=ArtifactStore(state),principal="test",workspace_id="runtime")
            result=backend.run(("python3","-c","print('x'*1000)"),".",5)
            self.assertEqual(result.status,"ok")
            self.assertTrue(result.truncated)
            self.assertEqual(len(result.stdout),128)
            self.assertTrue(result.artifacts)
            self.assertFalse(result.log_error)
            result=backend.run(("python3","-c","import time; time.sleep(10)"),".",0.2)
            self.assertEqual(result.status,"timeout")
            result=backend.run(("python3","-c","import os; assert not os.path.exists('/etc/passwd')"),".",5)
            self.assertEqual(result.status,"ok")
            result=backend.run(("python3","-c","import socket; s=socket.socket(); s.settimeout(1); assert s.connect_ex(('192.0.2.1',80)) != 0"),".",5)
            self.assertEqual(result.status,"ok")
