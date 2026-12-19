"""Run only in the dedicated transient test unit; no production services or remote Git."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from mcp_ssh.command_policy import CommandPolicy
from mcp_ssh.disk_guard import check_volume
from mcp_ssh.registry import Workspace
from mcp_ssh.service import compose


def delegate():
    if os.getuid() == 0:
        raise PermissionError("non-root test required")
    line = next(x for x in Path("/proc/self/cgroup").read_text().splitlines() if x.startswith("0::"))
    root = Path("/sys/fs/cgroup") / line[3:].lstrip("/")
    if not root.name.startswith("mcp-ssh-v2-runtime-") or not root.name.endswith(".service"):
        raise PermissionError("dedicated temporary systemd unit required")
    if (root/"cgroup.procs").read_text().split() != [str(os.getpid())]:
        raise RuntimeError("test unit contains other processes")
    if not {"cpu", "memory", "pids"} <= set((root/"cgroup.controllers").read_text().split()):
        raise RuntimeError("required cgroup controllers unavailable")
    leaf = root/"runner"
    leaf.mkdir()
    (leaf/"cgroup.procs").write_text(str(os.getpid()))
    (root/"cgroup.subtree_control").write_text("+cpu +memory +pids")
    return root


def workflow(volume, delegated):
    files = {
        "AGENTS.md": "Test fixture only.\n",
        "PROJECT_STATE.md": "Fix add().\n",
        "calc.py": "def add(a, b):\n    return a - b\n",
        "test_calc.py": "import unittest\nfrom calc import add\nclass TestCalc(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n",
    }
    for name, text in files.items():
        (volume/name).write_text(text)
    with tempfile.TemporaryDirectory() as state:
        policy = CommandPolicy(frozenset({"python"}), frozenset({"python3"}))
        router = compose({"demo": Workspace(volume, frozenset({"test"}), policy)},
                         {"demo": {"unit": [{"argv": ["python3", "-B", "-m", "unittest", "discover"]}]}},
                         state, delegated)
        def call(tool, action, payload, request_id, revision=None):
            request = dict(version="1.0", workspace_id="demo", request_id=request_id, action=action, payload=payload)
            if revision is not None:
                request["expected_revision"] = revision
            return router.call("test", tool, request)
        inspection = call("workspace", "inspect", {"paths": ["calc.py", "test_calc.py"]}, "inspect")
        assert inspection["status"] == "ok", inspection
        digest = inspection["data"]["excerpts"][0]["sha256"]
        def patch(body, request_id):
            return call("patch", "apply", {"edits": {"calc.py": body},
                        "expected_hashes": {"calc.py": digest}, "validation_profile": "unit"},
                        request_id, inspection["revision"])
        failed = patch("def add(a, b):\n    return a * b\n", "bad")
        assert failed["status"] == "failed" and failed["data"]["rollback"] == "completed", failed
        assert any(d["code"] == "STEP_FAILED" for d in failed["diagnostics"]), failed
        assert (volume/"calc.py").read_text() == files["calc.py"]
        success = patch("def add(a, b):\n    return a + b\n", "fix")
        assert success["status"] == "ok", success
        assert router.changes.ledger.validated("test", "demo", success["revision"])
        print("Real backend: inspect, failed validation rollback, successful patch + validation evidence: PASS", flush=True)


def main():
    volume = Path(sys.argv[1]).resolve(strict=True)
    if not volume.name.startswith("mcp-ssh-v2-runtime-") or volume.parent != Path("/run"):
        raise PermissionError("dedicated temporary test mount required")
    check_volume(volume)
    if any(volume.iterdir()):
        raise ValueError("empty mount required")
    delegated = delegate()
    env = dict(os.environ, MCP_REQUIRE_RUNTIME="1", MCP_TEST_VOLUME=str(volume), MCP_TEST_CGROUP=str(delegated))
    subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", "test_sandbox.py", "-v"],
                   env=env, check=True)
    workflow(volume, delegated)
    assert not list(delegated.glob("mcp-step-*")), "step cgroup cleanup incomplete"
    print("Runtime fixture complete; remaining security/remote/benchmark gates still require evidence.", flush=True)


if __name__ == "__main__":
    main()
