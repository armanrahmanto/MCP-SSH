"""Durable at-most-once reservation; interrupted operations require reconciliation."""
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

class ReplayConflict(RuntimeError):
    pass

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",",":"), ensure_ascii=False, allow_nan=False)

class ReplayLedger:
    def __init__(self, directory):
        root = Path(directory).resolve(strict=True)
        if not root.is_dir() or root.stat().st_mode & 0o077:
            raise PermissionError("private ledger directory required")
        self.path = root/"replay.sqlite3"
        with closing(self.connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS requests (principal TEXT, workspace TEXT, id TEXT, digest TEXT NOT NULL, response TEXT, PRIMARY KEY(principal,workspace,id))")
    def connect(self):
        return sqlite3.connect(self.path, timeout=5)
    def reserve(self, principal, tool, request):
        key = (principal,request["workspace_id"],request["request_id"])
        digest = hashlib.sha256(canonical([tool,request]).encode()).hexdigest()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT digest,response FROM requests WHERE principal=? AND workspace=? AND id=?",key).fetchone()
            if row:
                if row[0] != digest:
                    raise ReplayConflict("request payload changed")
                if row[1] is None:
                    raise ReplayConflict("request pending or interrupted; reconcile before retry")
                return json.loads(row[1])
            db.execute("INSERT INTO requests VALUES (?,?,?,?,NULL)",(*key,digest))
        return None
    def finish(self, principal, tool, request, response):
        key = (principal,request["workspace_id"],request["request_id"])
        digest = hashlib.sha256(canonical([tool,request]).encode()).hexdigest()
        body = canonical(response)
        if len(body.encode()) > 32768:
            raise ValueError("response too large")
        with closing(self.connect()) as db, db:
            cur = db.execute("UPDATE requests SET response=? WHERE principal=? AND workspace=? AND id=? AND digest=? AND response IS NULL",(body,*key,digest))
            if cur.rowcount != 1:
                raise ReplayConflict("no matching pending reservation")
