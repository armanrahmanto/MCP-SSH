"""Minimal durable job lifecycle. Reuse the existing execution and validation services."""
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Event, Lock, Thread
from uuid import uuid4

from .batch import CANCEL_EVENT
from .contracts import validate_request, ContractError
from .disk_guard import execution_lock
from .replay import ReplayConflict, canonical
from .resources import ResourceUnavailable
from .response_data import validate_action_response
from .revision import snapshot

ACTIVE = ("queued", "running")
MAX_JOBS = 256
PAGE = 2048


def steps_idle(root):
    """Require an empty trusted delegated step subtree."""
    if root is None:
        raise ResourceUnavailable("step subtree unavailable")
    root = Path(root)
    if (root/"cgroup.procs").read_text().strip() or any(p.is_dir() for p in root.iterdir()):
        raise ResourceUnavailable("step cgroups require reconciliation")


def reconcile_interrupted(db, principal, workspace, job_id, source):
    """Caller transaction preserves outcome and pending replay reservation."""
    if source not in ("cancel", "owner-cutover"):
        raise ValueError("invalid reconciliation source")
    db.execute("""CREATE TABLE IF NOT EXISTS job_reconciliations (
        id TEXT PRIMARY KEY, principal TEXT NOT NULL, workspace TEXT NOT NULL,
        previous_state TEXT NOT NULL, source TEXT NOT NULL, recorded_at TEXT NOT NULL)""")
    updated = db.execute("UPDATE jobs SET state='cancelled' WHERE id=? AND principal=? AND workspace=? AND state='interrupted'",
                         (job_id, principal, workspace))
    if updated.rowcount != 1:
        raise ResourceUnavailable("interrupted job changed")
    db.execute("INSERT INTO job_reconciliations VALUES (?,?,?,?,?,CURRENT_TIMESTAMP)",
               (job_id, principal, workspace, "interrupted", source))


class JobService:
    def __init__(self, registry, ledger, lock_root, owner_directory, execution, changes, *, delegated_root=None):
        self.registry, self.ledger = registry, ledger
        self.lock_root = Path(lock_root).resolve(strict=True)
        self.execution, self.changes = execution, changes
        self.delegated_root = delegated_root
        self.mutex = Lock()
        self.active = None
        self.closed = False
        # One service owns job recovery, never a second live process.
        self.owner = execution_lock(owner_directory)
        self.owner.__enter__()
        try:
            with closing(ledger.connect()) as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, principal TEXT NOT NULL, workspace TEXT NOT NULL,
                    revision TEXT NOT NULL, state TEXT NOT NULL, result TEXT)""")
                db.execute("CREATE TABLE IF NOT EXISTS job_contexts (id TEXT PRIMARY KEY, context TEXT NOT NULL)")
                db.execute("UPDATE jobs SET state='interrupted' WHERE state IN ('queued','running')")
        except BaseException:
            self.owner.__exit__(None, None, None)
            raise

    def close(self):
        with self.mutex:
            if self.active is not None:
                raise RuntimeError("job still active")
            if not self.closed:
                self.closed = True
                self.owner.__exit__(None, None, None)

    def _row(self, principal, workspace, job_id):
        with closing(self.ledger.connect()) as db:
            return db.execute("SELECT revision,state,result FROM jobs WHERE principal=? AND workspace=? AND id=?",
                              (principal, workspace, job_id)).fetchone()

    def _envelope(self, req, status, summary, data=None, revision=None, cursor=None):
        result = dict(version="1.0", request_id=req["request_id"], status=status,
                      summary=summary, revision=revision, diagnostics=[], artifacts=[],
                      truncated=cursor is not None, next_action=None, data=data or {}, cursor=cursor)
        validate_action_response("job", req["action"], result)
        return result

    def _persist(self, job_id, state, result=None):
        body = canonical(result) if result is not None else None
        if body is not None and len(body.encode()) > 32768:
            raise ValueError("job result too large")
        with closing(self.ledger.connect()) as db, db:
            db.execute("UPDATE jobs SET state=?,result=? WHERE id=?", (state, body, job_id))

    def _context(self, principal, alias, workspace):
        approval = getattr(self.execution, "command_approval", None)
        policy = approval.scope(principal, alias, workspace) if approval else None
        return hashlib.sha256(canonical([workspace.context_identity(), policy, self.ledger.validation_contexts.get(alias)]).encode()).hexdigest()

    def _worker(self, principal, job_id, operation, child, event, expected_context):
        token = CANCEL_EVENT.set(event)
        try:
            if event.is_set():
                self._persist(job_id, "cancelled")
                return
            try:
                workspace = self.registry.authorize(principal, child["workspace_id"])
                compatible = self._context(principal, child["workspace_id"], workspace) == expected_context
            except PermissionError:
                compatible = False
            if not compatible:
                result = dict(version="1.0", request_id=child["request_id"], status="conflict",
                              summary="CONTEXT_CHANGED", revision=child["expected_revision"],
                              diagnostics=[], artifacts=[], truncated=False, next_action=None, data={}, cursor=None)
                validate_action_response(operation, "run", result)
                self._persist(job_id, "failed", result)
                return
            self._persist(job_id, "running")
            result = (self.execution.execute(principal, child) if operation == "execute"
                      else self.changes.run(principal, "validate", child))
            validate_action_response(operation, "run", result)
            cancelled = any(s["status"] == "cancelled" for s in result["data"].get("steps", []))
            state = ("succeeded" if result["status"] == "ok" else
                     "cancelled" if cancelled else
                     "interrupted" if result["summary"] == "RECONCILIATION_REQUIRED" else "failed")
            self._persist(job_id, state, result)
        except Exception:
            # Unknown side effects: never rerun this job automatically.
            self._persist(job_id, "interrupted")
        finally:
            CANCEL_EVENT.reset(token)
            with self.mutex:
                self.active = None

    def _start(self, principal, workspace, req):
        reply = lambda status, summary, data=None, rev=None: self._envelope(req, status, summary, data, rev)
        if self.active is not None:
            return reply("failed", "BUSY")
        lock = self.lock_root / hashlib.sha256(str(workspace.root).encode()).hexdigest()
        lock.mkdir(mode=0o700, exist_ok=True)
        try:
            with execution_lock(lock):
                rev = snapshot(workspace.root)
        except ResourceUnavailable:
            return reply("failed", "BUSY")
        if rev != req["expected_revision"]:
            return reply("conflict", "STALE_REVISION", rev=rev)
        job_id = uuid4().hex
        context = self._context(principal, req["workspace_id"], workspace)
        with closing(self.ledger.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] >= MAX_JOBS:
                return reply("failed", "JOB_CAPACITY")
            if db.execute("SELECT 1 FROM jobs WHERE state IN ('queued','running')").fetchone():
                return reply("failed", "BUSY")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,NULL)",
                       (job_id, principal, req["workspace_id"], rev, "queued"))
            db.execute("INSERT INTO job_contexts VALUES (?,?)", (job_id, context))
        operation = req["payload"]["operation"]
        child = dict(version="1.0", workspace_id=req["workspace_id"], request_id="job." + job_id,
                     action="run", expected_revision=rev, payload=dict(req["payload"]["payload"], mode="sync"))
        event = Event()
        thread = Thread(target=self._worker, args=(principal, job_id, operation, child, event, context), daemon=True)
        accepted = reply("accepted", "QUEUED", dict(job_id=job_id, state="queued"), rev)
        # Persist the receipt before execution; a restart never repeats a queued job.
        try:
            self.ledger.finish(principal, "job", req, accepted)
        except Exception:
            self._persist(job_id, "interrupted")
            raise
        self.active = (job_id, event, thread)
        try:
            thread.start()
        except RuntimeError:
            self.active = None
            self._persist(job_id, "interrupted")
        return accepted

    def _read(self, principal, req, row):
        job_id = req["payload"]["job_id"]
        rev, state, body = row
        data = dict(job_id=job_id, state=state)
        cursor = req["payload"].get("cursor")
        if req["action"] == "status":
            if cursor:
                return self._envelope(req, "failed", "INVALID_CURSOR")
            if body is not None and state not in ACTIVE:
                original=json.loads(body)
                data["outcome"]={k:original[k] for k in ("status","summary","revision") }
                data["outcome"]["reused"]=bool(original["data"].get("reused"))
                data["outcome"]["artifacts"]=len(original["artifacts"])
                rev=original.get("revision")
            return self._envelope(req, "ok", state.upper(), data, rev)
        if state in ACTIVE:
            return self._envelope(req, "accepted", state.upper(), data, rev)
        status = "ok" if state == "succeeded" else "failed"
        if body is None:
            return self._envelope(req, status, state.upper(), data, rev)
        original = json.loads(body)
        rev = original.get("revision")
        if not cursor:
            try:
                return self._envelope(req, status, state.upper(), dict(data, result=original), rev)
            except ContractError:
                pass
        # Only oversized results need paging. The cursor is scoped to this exact job.
        offset = 0
        if cursor:
            prefix, sep, value = cursor.partition(":")
            if prefix != job_id or not sep or not value.isascii() or not value.isdecimal() or len(value) > 6:
                return self._envelope(req, "failed", "INVALID_CURSOR")
            offset = int(value)
            if offset % PAGE or offset >= len(body):
                return self._envelope(req, "failed", "INVALID_CURSOR")
        end = min(offset + PAGE, len(body))
        return self._envelope(req, status, state.upper(), dict(data, result_json=body[offset:end]),
                              rev, f"{job_id}:{end}" if end < len(body) else None)

    def _cancel(self, principal, workspace, req, row):
        rev, state, _ = row
        job_id = req["payload"]["job_id"]
        if req["expected_revision"] != rev:
            return self._envelope(req, "conflict", "STALE_JOB_REVISION", revision=rev)
        data = dict(job_id=job_id, state=state)
        if state in ACTIVE:
            if self.active is None or self.active[0] != job_id:
                return self._envelope(req, "failed", "RECONCILIATION_REQUIRED")
            self.active[1].set()
            return self._envelope(req, "accepted", "CANCEL_REQUESTED", data, rev)
        if state == "interrupted":
            if self.active is not None:
                return self._envelope(req, "failed", "RECONCILIATION_REQUIRED")
            lock = self.lock_root / hashlib.sha256(str(workspace.root).encode()).hexdigest()
            lock.mkdir(mode=0o700, exist_ok=True)
            try:
                with execution_lock(lock):
                    steps_idle(self.delegated_root)
                    with closing(self.ledger.connect()) as db, db:
                        db.execute("BEGIN IMMEDIATE")
                        reconcile_interrupted(db, principal, req["workspace_id"], job_id, "cancel")
            except (ResourceUnavailable, OSError):
                return self._envelope(req, "failed", "RECONCILIATION_REQUIRED")
            data["state"] = "cancelled"
            return self._envelope(req, "ok", "INTERRUPTED_RECONCILED", data, rev)
        return self._envelope(req, "ok", state.upper(), data, rev)

    def run(self, principal, tool, req):
        validate_request("job", req)
        try:
            workspace = self.registry.authorize(principal, req["workspace_id"])
        except PermissionError:
            return self._envelope(req, "denied", "DENIED")
        try:
            with self.mutex:
                if self.closed:
                    return self._envelope(req, "failed", "JOB_SERVICE_CLOSED")
                action = req["action"]
                if action in ("status", "result"):
                    row = self._row(principal, req["workspace_id"], req["payload"]["job_id"])
                    return self._read(principal, req, row) if row else self._envelope(req, "denied", "DENIED")
                previous = self.ledger.reserve(principal, "job", req)
                if previous is not None:
                    return previous
                if action == "start":
                    result = self._start(principal, workspace, req)
                    if result["status"] == "accepted":
                        return result  # receipt already persisted
                else:
                    row = self._row(principal, req["workspace_id"], req["payload"]["job_id"])
                    result = self._cancel(principal, workspace, req, row) if row else self._envelope(req, "denied", "DENIED")
                self.ledger.finish(principal, "job", req, result)
                return result
        except ReplayConflict:
            return self._envelope(req, "conflict", "REPLAY_CONFLICT")
        except (OSError, sqlite3.Error, ResourceUnavailable, RuntimeError, ValueError):
            return self._envelope(req, "failed", "RECONCILIATION_REQUIRED")
