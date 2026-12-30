import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
from scripts.v3_cutover import ledger,source_files


class CutoverTests(unittest.TestCase):
    def test_exact_pending_and_no_active_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=Path(tmp)
            (state/"ledger").mkdir()
            with closing(sqlite3.connect(state/"ledger/replay.sqlite3")) as db, db:
                db.executescript("""
                    CREATE TABLE requests (workspace TEXT,id TEXT,response TEXT);
                    CREATE TABLE command_approvals (scope TEXT);
                    CREATE TABLE jobs (state TEXT);
                    INSERT INTO requests VALUES ('one','old',NULL);
                    INSERT INTO jobs VALUES ('succeeded');
                """)
            self.assertEqual(ledger(state,{("one","old")}),dict(requests=1,command_approvals=0,jobs=1))
            with self.assertRaises(RuntimeError):
                ledger(state,set())
            with closing(sqlite3.connect(state/"ledger/replay.sqlite3")) as db, db:
                db.execute("INSERT INTO jobs VALUES ('running')")
            with self.assertRaises(RuntimeError):
                ledger(state,{("one","old")})

    def test_source_comparison_ignores_generated_cache_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"module.py").write_bytes(b"code")
            (root/"__pycache__").mkdir()
            (root/"__pycache__"/"module.pyc").write_bytes(b"cache")
            self.assertEqual(source_files(root),{"module.py":b"code"})
            (root/"link").symlink_to(root/"module.py")
            with self.assertRaises(ValueError):
                source_files(root)
