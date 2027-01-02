import json
import unittest
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from scripts import workspace_manager as manager
from mcp_ssh.command_policy import PolicyDenied


class ProfileSecurityTests(unittest.TestCase):
    def test_unapproved_command_rejected_before_activation(self):
        config = {"workspaces": {"demo": {"groups": [], "executables": []}}}
        args = Namespace(id="demo", operation="set", name="official",
                         steps_json=json.dumps([{"argv": ["unapproved-command"]}]))
        with patch.object(manager, "registered", return_value=(None, None, None, None)), patch.object(manager, "activate") as activate:
            with self.assertRaises(PolicyDenied):
                manager.manage_validation_profile(config, args)
            activate.assert_not_called()
            self.assertNotIn("official", config["profiles"]["demo"])

    def test_default_cannot_be_removed(self):
        config = {"profiles": {"demo": {"official": []}},
                  "default_validation_profiles": {"demo": "official"}}
        args = Namespace(id="demo", operation="remove", name="official")
        with patch.object(manager, "registered", return_value=(None, None, None, None)), patch.object(manager, "activate") as activate, patch.object(manager, "fail", side_effect=ValueError):
            with self.assertRaises(ValueError):
                manager.manage_validation_profile(config, args)
            activate.assert_not_called()
            self.assertIn("official", config["profiles"]["demo"])
