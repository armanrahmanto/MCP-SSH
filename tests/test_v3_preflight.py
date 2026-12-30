import copy
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location("v3_preflight",Path(__file__).resolve().parents[1]/"scripts/v3_preflight.py")
preflight=importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)


class PreflightTests(unittest.TestCase):
    def test_candidate_compatibility(self):
        old={"principal":"p","state_directory":"/state","delegated_root":"/cgroup",
             "workspaces":{"demo":{"root":"/workspace","groups":["python"],"executables":["python3"],"postgres":{"secret":"private"}}}}
        candidate=copy.deepcopy(old)
        candidate["global_command_policy"]={"revision":"r1"}
        candidate["workspaces"]["demo"]["environment"]={"revision":"r1"}
        self.assertTrue(preflight.compare(old,candidate))
        for key in ("principal","state_directory","delegated_root"):
            changed=copy.deepcopy(candidate)
            changed[key]="other"
            self.assertFalse(preflight.compare(old,changed))
        changed=copy.deepcopy(candidate)
        changed["workspaces"]["demo"]["postgres"]["secret"]="changed"
        self.assertFalse(preflight.compare(old,changed))
        changed=copy.deepcopy(candidate)
        changed["workspaces"]["demo"]["executables"].append("git")
        self.assertFalse(preflight.compare(old,changed))

    def test_actual_readonly_ledger_and_blockers(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            state=root/"state"
            state.mkdir(mode=0o700)
            (state/"ledger").mkdir(mode=0o700)
            workspace=root/"workspace"
            workspace.mkdir()
            delegated=root/"delegated"
            delegated.mkdir()
            path=state/"ledger"/"replay.sqlite3"
            with sqlite3.connect(path) as db:
                db.executescript("CREATE TABLE jobs(state TEXT); INSERT INTO jobs VALUES ('running'),('interrupted');"
                    "CREATE TABLE requests(response TEXT); INSERT INTO requests VALUES (NULL),('secret-value');"
                    "CREATE TABLE command_approvals(command TEXT); INSERT INTO command_approvals VALUES ('python');")
            before=path.read_bytes()
            config=dict(principal="secret-principal",state_directory=str(state),delegated_root=str(delegated),
                        workspaces={"demo":dict(root=str(workspace),postgres={"password":"secret-value"})})
            result=preflight.inventory(config,os.getuid())
            self.assertEqual(result["ledger"]["pending_requests"],1)
            self.assertIn("ACTIVE_JOBS",result["blockers"])
            self.assertIn("UNRESOLVED_OPERATIONS_REVIEW",result["blockers"])
            self.assertIn("WORKSPACE_VOLUME_GATE:demo",result["blockers"])
            self.assertNotIn("secret",json.dumps(result))
            self.assertNotIn(temp,json.dumps(result))
            self.assertEqual(path.read_bytes(),before)
            path.unlink()
            result=preflight.inventory(config,os.getuid())
            self.assertIn("STATE_OR_LEDGER_UNREADABLE",result["blockers"])
            self.assertFalse(path.exists())
