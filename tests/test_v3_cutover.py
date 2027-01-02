import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
from scripts.v3_cutover import (ledger,source_files,copy_runtime,verify_runtime,
                                swap_runtime,restore_runtime,verify_upgrade_policy,reconcile_cutover_jobs)


class CutoverTests(unittest.TestCase):
    def test_existing_policy_requires_explicit_upgrade(self):
        for report in ({"existing_global_policy": True,"existing_host_diagnostics": False},
                       {"existing_global_policy": False,"existing_host_diagnostics": True}):
            with self.assertRaises(RuntimeError):
                verify_upgrade_policy(report,False)
            verify_upgrade_policy(report,True)
        legacy={"existing_global_policy": False,"existing_host_diagnostics": False}
        verify_upgrade_policy(legacy,False)
        with self.assertRaises(RuntimeError):
            verify_upgrade_policy(legacy,True)

    def test_exact_pending_and_no_active_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=Path(tmp)
            (state/"ledger").mkdir()
            with closing(sqlite3.connect(state/"ledger/replay.sqlite3")) as db, db:
                db.executescript("""
                    CREATE TABLE requests (workspace TEXT,id TEXT,response TEXT);
                    CREATE TABLE command_approvals (scope TEXT);
                    CREATE TABLE jobs (workspace TEXT,id TEXT,state TEXT);
                    INSERT INTO requests VALUES ('one','old',NULL);
                    INSERT INTO jobs VALUES ('one','done','succeeded');
                """)
            self.assertEqual(ledger(state,{("one","old")}),dict(requests=1,command_approvals=0,jobs=1))
            with self.assertRaises(RuntimeError):
                ledger(state,set())
            with closing(sqlite3.connect(state/"ledger/replay.sqlite3")) as db, db:
                db.execute("INSERT INTO jobs VALUES ('one','active','running')")
            with self.assertRaises(RuntimeError):
                ledger(state,{("one","old")})

    def test_exact_interrupted_recovery_preserves_receipts_and_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=Path(tmp); (state/"ledger").mkdir()
            with closing(sqlite3.connect(state/"ledger/replay.sqlite3")) as db, db:
                db.executescript("""CREATE TABLE requests (workspace TEXT,id TEXT,response TEXT);
                    CREATE TABLE command_approvals (scope TEXT);
                    CREATE TABLE jobs (id TEXT,principal TEXT,workspace TEXT,state TEXT,result TEXT);
                    INSERT INTO requests VALUES ('w','job.old',NULL);
                    INSERT INTO jobs VALUES ('old','p','w','interrupted','previous outcome');""")
            pending={("w","job.old")}; interrupted={("w","old")}
            with self.assertRaises(RuntimeError): ledger(state,pending)
            counts=ledger(state,pending,interrupted)
            with self.assertRaises(RuntimeError): reconcile_cutover_jobs(state,pending,{("w","wrong")})
            reconcile_cutover_jobs(state,pending,interrupted)
            self.assertEqual(ledger(state,pending),counts)
            with closing(sqlite3.connect(state/"ledger/replay.sqlite3")) as db:
                self.assertEqual(db.execute("SELECT state,result FROM jobs").fetchone(),("cancelled","previous outcome"))
                self.assertEqual(db.execute("SELECT response FROM requests").fetchone(),(None,))
                self.assertEqual(db.execute("SELECT previous_state,source FROM job_reconciliations").fetchone(),("interrupted","owner-cutover"))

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

    def test_runtime_copy_swap_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            old,new,live,stage,backup=(root/name for name in ("old","new","live","stage","backup"))
            for path in (old,new):
                (path/"mcp_ssh").mkdir(parents=True)
                (path/"schemas").mkdir()
                (path/"mcp_ssh"/"module.py").write_text(path.name)
                for filename in ("protocol.json","response-data.json"):
                    (path/"schemas"/filename).write_text(path.name)
            for path in (live,stage,backup):
                path.mkdir()
            copy_runtime(old,live)
            copy_runtime(new,stage)
            copy_runtime(live,backup,prefix="previous-")
            for name in ("mcp_ssh","schemas"):
                self.assertEqual(source_files(backup/("previous-"+name)),source_files(old/name))
            moved=[]
            swap_runtime(live,stage,moved)
            verify_runtime(live,new)
            with self.assertRaises(RuntimeError):
                verify_runtime(live,old)
            restore_runtime(live,stage,moved)
            verify_runtime(live,old)

            # Failure after moving the old schema but before installing the new one.
            stage2=root/"stage2"
            stage2.mkdir()
            copy_runtime(new,stage2)
            import shutil
            shutil.rmtree(stage2/"schemas")
            moved=[]
            with self.assertRaises(FileNotFoundError):
                swap_runtime(live,stage2,moved)
            self.assertEqual(moved,["mcp_ssh","schemas"])
            restore_runtime(live,stage2,moved)
            verify_runtime(live,old)

            # The original bug must fail before stopping the service.
            (new/"schemas"/"protocol.json").unlink()
            bad=root/"bad-stage"
            bad.mkdir()
            with self.assertRaises(RuntimeError):
                copy_runtime(new,bad)
