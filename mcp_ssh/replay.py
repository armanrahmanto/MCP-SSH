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
    def __init__(self, directory, *, max_requests=4096):
        if type(max_requests) is not int or not 1 <= max_requests <= 4096:
            raise ValueError("invalid ledger capacity")
        self.max_requests = max_requests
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
            if db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] >= self.max_requests:
                raise ReplayConflict("ledger capacity exhausted; operator required")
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

    def validated(self, principal, workspace, revision):
        """Only completed successful validation of the exact revision qualifies."""
        if not revision:
            return False
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT response FROM requests WHERE principal=? AND workspace=? AND response IS NOT NULL",
                (principal, workspace))
            for (body,) in rows:
                result = json.loads(body)
                if (result.get("revision") == revision
                        and result.get("status") == "ok"
                        and result.get("summary") == "ok"
                        and result.get("data", {}).get("steps")):
                    # Tool identity must be persisted separately before this
                    # response can authorize publication.
                    continue
        return False
