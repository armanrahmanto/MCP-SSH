"""Focused regression: resume an isolated clone and roll back failed activation."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from scripts import workspace_manager as wm


class WorkspaceManagerTests(unittest.TestCase):
    def test_resume_without_context_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "example"
            root.mkdir()
            (root / ".git").mkdir()
            args = wm.argparse.Namespace(id=None, repo="owner/Example", branch="main",
                                        size=1024, source=None)
            config = {"workspaces": {}, "profiles": {}}
            with patch.object(wm, "paths", return_value=(root, root.with_suffix(".img"),
                              root.with_suffix(".mount"), root.with_suffix(".conf"))), \
                 patch.object(wm, "mounted", return_value=True), \
                 patch.object(wm, "verify_mount"), patch.object(wm, "identity"), \
                 patch.object(wm, "git"), patch.object(wm, "clean"), patch.object(wm, "volume"), \
                 patch.object(wm, "remote_ref") as remote, \
                 patch.object(wm,"approved_target",return_value={"url":"https://github.com/owner/Example.git","branch":"main","allow_push":False}), \
                 patch.object(wm, "git_text", return_value="abc123"), \
                 patch.object(wm, "activate") as activate:
                wm.add(config, args)
            remote.assert_not_called()
            self.assertEqual(config["workspaces"]["example"]["root"], str(root))
            self.assertEqual(config["profiles"]["example"], {})
            self.assertFalse(config["remote_targets"]["example"]["allow_push"])
            activate.assert_called_once()

    def test_activation_failure_restores_config_and_drop_in(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config.json"
            initial = {"workspaces": {"pilot": {"root": "/pilot"}}}
            config.write_text(json.dumps(initial))
            drop = root / "workspace.conf"
            drop.write_text("previous")
            backup = root / "backup"
            backup.mkdir()
            failure = wm.subprocess.CalledProcessError(1, "restart")
            with patch.object(wm, "CONFIG", config), \
                 patch.object(wm.tempfile, "mkdtemp", return_value=str(backup)), \
                 patch.object(wm, "run", side_effect=[None, failure, None, None]):
                with self.assertRaises(wm.subprocess.CalledProcessError):
                    wm.activate({"workspaces": {}}, drop, "new")
            self.assertEqual(json.loads(config.read_text()), initial)
            self.assertEqual(drop.read_text(), "previous")
