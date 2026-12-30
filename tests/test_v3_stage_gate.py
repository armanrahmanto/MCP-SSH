import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
from scripts.v3_stage_gate import seed_legacy,execute
from mcp_ssh.replay import ReplayLedger, ReplayConflict
from mcp_ssh.contracts import validate_request


class StageFixtureTests(unittest.TestCase):
    def test_legacy_fixture_pending_survives_additive_schema(self):
        with tempfile.TemporaryDirectory() as state:
            state=Path(state)
            pending=execute("one","stage-pending","revision","print('not run')")
            validate_request("execute",pending)
            seed_legacy(state,pending)
            ledger=ReplayLedger(state/"ledger")
            with self.assertRaises(ReplayConflict):
                ledger.reserve("stage","execute",pending)
            with closing(sqlite3.connect(ledger.path)) as db:
                self.assertEqual(db.execute("SELECT response FROM requests WHERE id='stage-pending'").fetchone(),(None,))
                self.assertEqual(db.execute("SELECT command FROM command_approvals").fetchone(),("python3",))
