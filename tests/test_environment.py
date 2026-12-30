import os
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from mcp_ssh.environment import EnvironmentProfile, EnvironmentUnavailable
from mcp_ssh.registry import Registry, Workspace
from mcp_ssh.command_policy import CommandPolicy
from mcp_ssh.replay import ReplayLedger
from mcp_ssh.sandbox import BubblewrapBackend
from mcp_ssh.resources import ResourceUnavailable
from mcp_ssh.revision import snapshot


class EnvironmentTests(unittest.TestCase):
    def test_independent_python_envs_and_mounts(self):
        with tempfile.TemporaryDirectory() as tmp, patch("mcp_ssh.cache.check_volume"), patch("mcp_ssh.environment.OWNER_UID", os.getuid()):
            root = Path(tmp)
            work = root/"work"
            work.mkdir()
            before = snapshot(work)
            for version in ("one", "two"):
                cache = root/version
                cache.mkdir(mode=0o700)
                venv = cache/"python-venv"
                subprocess.run(["/usr/bin/python3", "-m", "venv", "--without-pip", "--copies", str(venv)], check=True)
                python = venv/"bin/python"
                site = Path(subprocess.check_output([str(python), "-c", "import sysconfig;print(sysconfig.get_path('purelib'))"], text=True).strip())
                (site/"u2_fixture.py").write_text(f"VERSION = {version!r}\n")
                profile = EnvironmentProfile.from_config({"revision": version, "python_venv": True})
                self.assertEqual(profile.validate(cache), venv)
                backend = BubblewrapBackend(work, executable="/bin/true", cache=cache, environment=profile)
                cmd = backend.command(("python3", "-c", "import u2_fixture;print(u2_fixture.VERSION)"), ".")
                self.assertIn(str(venv), cmd)
                self.assertEqual(cmd[-3:], ["/venv/bin/python", "-c", "import u2_fixture;print(u2_fixture.VERSION)"])
                # Execute real local fixture interpreters; sandbox launch is separately gated.
                self.assertEqual(subprocess.check_output([str(python), *cmd[-2:]], text=True).strip(), version)
                pytest = backend.command(("pytest", "-q"), ".")
                self.assertEqual(pytest[-4:], ["/venv/bin/python", "-m", "pytest", "-q"])
                git = backend.command(("git", "status"), ".")
                self.assertEqual(git[-2:], ["git", "status"])
                self.assertNotIn("/venv/bin:/usr/bin:/bin", git)
                with backend.clean_validation():
                    validation = backend.command(("python", "-V"), ".")
                    self.assertIn(str(venv), validation)
                    self.assertNotIn(str(cache/"work"), validation)
                (venv/"bad").symlink_to(work)
                with self.assertRaises(ResourceUnavailable):
                    profile.validate(cache)
            self.assertEqual(snapshot(work), before)
            self.assertEqual(BubblewrapBackend(work, executable="/bin/true").command(("python", "-V"), ".")[-2:], ["python", "-V"])

    def test_config_and_context_validation_evidence(self):
        for bad in ({"revision": "v1", "python_venv": False}, {"revision": "v1", "python_venv": True, "path": "/etc"}, {}):
            with self.assertRaises(ValueError):
                EnvironmentProfile.from_config(bad)
        profile = EnvironmentProfile("v1")
        with self.assertRaises(EnvironmentUnavailable):
            profile.path(None)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root/"work"; work.mkdir()
            state = root/"state"; state.mkdir(mode=0o700)
            policy = CommandPolicy(frozenset({"python"}), frozenset({"python3"}))
            first = Workspace(work, frozenset({"p"}), policy, root/"cache", environment=profile)
            second = Workspace(work, frozenset({"p"}), policy, root/"cache", environment=EnvironmentProfile("v2"))
            self.assertNotEqual(first.context_identity(), second.context_identity())
            self.assertEqual(Registry({"w": first}).authorize("p", "w").environment, profile)
            rev = snapshot(work)
            def validate(ledger, rid):
                req = dict(version="1.0", request_id=rid, workspace_id="w", expected_revision=rev, action="run", payload={"profile":"unit"})
                result = dict(version="1.0", request_id=rid, status="ok", revision=rev,
                              summary="ok", data={"steps":[dict(index=0,status="ok",exit_code=0,duration_ms=1,stdout="",stderr="",truncated=False)]}, diagnostics=[],
                              artifacts=[], truncated=False, next_action=None, cursor=None)
                ledger.reserve("p","validate",req)
                ledger.finish("p","validate",req,result)
            legacy = ReplayLedger(state)
            validate(legacy, "legacy")
            scoped = ReplayLedger(state, validation_contexts={"w":first.context_identity()})
            self.assertFalse(scoped.validated("p","w",rev))
            validate(scoped, "v1")
            self.assertTrue(scoped.validated("p","w",rev))
            self.assertFalse(ReplayLedger(state, validation_contexts={"w":second.context_identity()}).validated("p","w",rev))
            self.assertTrue(legacy.validated("p","w",rev))
