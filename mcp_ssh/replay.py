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
    def __init__(self, directory, *, max_requests=4096, validation_contexts=None, required_profiles=None):
        if type(max_requests) is not int or not 1 <= max_requests <= 4096:
            raise ValueError("invalid ledger capacity")
        self.max_requests = max_requests
        self.validation_contexts = dict(validation_contexts or {})
        self.required_profiles = dict(required_profiles or {})
        root = Path(directory).resolve(strict=True)
        if not root.is_dir() or root.stat().st_mode & 0o077:
            raise PermissionError("private ledger directory required")
        self.path = root/"replay.sqlite3"
        with closing(self.connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS requests (principal TEXT, workspace TEXT, id TEXT, digest TEXT NOT NULL, response TEXT, PRIMARY KEY(principal,workspace,id))")
            db.execute("CREATE TABLE IF NOT EXISTS command_approvals (scope TEXT, command TEXT, PRIMARY KEY(scope,command))")
            db.execute("CREATE TABLE IF NOT EXISTS validation_evidence (principal TEXT, workspace TEXT, revision TEXT, PRIMARY KEY(principal,workspace,revision))")
            db.execute("CREATE TABLE IF NOT EXISTS validation_context_evidence (principal TEXT, workspace TEXT, revision TEXT, context TEXT, PRIMARY KEY(principal,workspace,revision,context))")
            db.execute("CREATE TABLE IF NOT EXISTS validation_receipts (principal TEXT, workspace TEXT, revision TEXT, context TEXT, profile TEXT, request_id TEXT, PRIMARY KEY(principal,workspace,revision,context,profile))")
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
    def finish(self, principal, tool, request, response, *, patch_validated=False, validation_profile=None):
        key = (principal,request["workspace_id"],request["request_id"])
        digest = hashlib.sha256(canonical([tool,request]).encode()).hexdigest()
        body = canonical(response)
        if len(body.encode()) > 32768:
            raise ValueError("response too large")
        with closing(self.connect()) as db, db:
            cur = db.execute("UPDATE requests SET response=? WHERE principal=? AND workspace=? AND id=? AND digest=? AND response IS NULL",(body,*key,digest))
            if cur.rowcount != 1:
                raise ReplayConflict("no matching pending reservation")

            validated_patch = (tool == "patch" and patch_validated and request["action"] == "apply"
                               and bool(request["payload"].get("validation_profile")))
            if (tool == "validate" or validated_patch) and response.get("status") == "ok" and response.get("revision"):
                from .response_data import validate_action_response
                validate_action_response(tool, request["action"], response)
                context = self.validation_contexts.get(request["workspace_id"])
                key = (principal, request["workspace_id"], response["revision"])
                if context is None:
                    db.execute("INSERT OR IGNORE INTO validation_evidence VALUES (?,?,?)", key)
                else:
                    db.execute("INSERT OR IGNORE INTO validation_context_evidence VALUES (?,?,?,?)", (*key, context))
                profile = validation_profile or request["payload"].get("profile") or request["payload"].get("validation_profile")
                if profile:
                    db.execute("INSERT OR IGNORE INTO validation_receipts VALUES (?,?,?,?,?,?)", (*key, context or "", profile, request["request_id"]))

    def validated(self, principal, workspace, revision):
        if not revision:
            return False
        required = self.required_profiles.get(workspace)
        if required is not None:
            return any(r["profile"] == required for r in self.validation_receipts(principal,workspace,revision))
        with closing(self.connect()) as db:
            context = self.validation_contexts.get(workspace)
            if context is not None:
                return db.execute("SELECT 1 FROM validation_context_evidence WHERE principal=? AND workspace=? AND revision=? AND context=?",
                                  (principal, workspace, revision, context)).fetchone() is not None
            return db.execute(
                "SELECT 1 FROM validation_evidence WHERE principal=? AND workspace=? AND revision=?",
                (principal, workspace, revision)).fetchone() is not None

    def validation_receipts(self, principal, workspace, revision):
        context = self.validation_contexts.get(workspace) or ""
        with closing(self.connect()) as db:
            return [dict(profile=row[0], request_id=row[1]) for row in db.execute(
                "SELECT profile,request_id FROM validation_receipts WHERE principal=? AND workspace=? AND revision=? AND context=? ORDER BY profile",
                (principal,workspace,revision,context))]

    def approved_commands(self, scope):
        with closing(self.connect()) as db:
            return frozenset(row[0] for row in db.execute("SELECT command FROM command_approvals WHERE scope=?", (scope,)))

    def approve_commands(self, scope, commands):
        with closing(self.connect()) as db, db:
            db.executemany("INSERT OR IGNORE INTO command_approvals VALUES (?,?)", ((scope,c) for c in commands))
