"""Internal synchronous execute dispatcher."""
import hashlib
import sqlite3
from pathlib import Path
from .batch import run_batch
from .contracts import validate_request, ContractError
from .command_policy import PolicyDenied, available_for_approval
from .response_data import validate_action_response
from .disk_guard import execution_lock
from .replay import ReplayConflict
from .revision import snapshot
from .resources import ResourceUnavailable
from .sandbox import SandboxUnavailable

def envelope(req,status,revision=None,code=None,data=None,artifacts=None,truncated=False):
    result=dict(version="1.0",request_id=req["request_id"],status=status,revision=revision,
                summary=code or status,diagnostics=[] if not code else [dict(code=code,message=code,severity="error")],
                artifacts=artifacts or [],truncated=truncated,next_action=None,data=data or {},cursor=None)
    if truncated and not artifacts:
        result.update(status="partial",summary="LOG_UNAVAILABLE",truncated=False)
        result["diagnostics"].append(dict(code="LOG_UNAVAILABLE",message="Output omitted without retrievable artifact",severity="error"))
    validate_action_response("execute","run",result)
    return result

class Dispatcher:
    def __init__(self, registry, ledger, lock_root, backend_factory, command_approval=None):
        self.registry,self.ledger,self.lock_root,self.backend_factory=registry,ledger,Path(lock_root).resolve(strict=True),backend_factory
        self.command_approval=command_approval
    def execute(self, principal, req):
        validate_request("execute",req)
        try:
            workspace=self.registry.authorize(principal,req["workspace_id"])
        except PermissionError:
            return envelope(req,"denied",code="DENIED")
        if req["payload"].get("mode","sync")!="sync":
            return envelope(req,"failed",code="INVALID_INPUT")
        lock=self.lock_root/hashlib.sha256(str(workspace.root).encode()).hexdigest()
        try:
            lock.mkdir(mode=0o700,exist_ok=True)
            with execution_lock(lock):
                return self._locked(principal,req,workspace)
        except ReplayConflict:
            return envelope(req,"conflict",code="REPLAY_CONFLICT")
        except ResourceUnavailable:
            return envelope(req,"failed",code="RESOURCE_LIMIT")
        except (OSError, sqlite3.Error, ContractError):
            return envelope(req,"failed",code="INTERNAL")
    def _locked(self,principal,req,workspace):
        previous=self.ledger.reserve(principal,"execute",req)
        if previous is not None:
            validate_action_response("execute","run",previous)
            return previous
        try:
            result=self._perform(principal,req,workspace)
        except PolicyDenied:
            result=envelope(req,"denied",code="DENIED")
        except Exception:
            # Side effects may have occurred. Leave reservation pending; never replay.
            return envelope(req,"partial",code="RECONCILIATION_REQUIRED")
        try:
            self.ledger.finish(principal,"execute",req,result)
        except (OSError, sqlite3.Error, ReplayConflict, ValueError):
            return envelope(req,"partial",code="RECONCILIATION_REQUIRED")
        return result
    def _perform(self,principal,req,workspace):
        try:
            revision=snapshot(workspace.root)
        except (OSError,ResourceUnavailable):
            return envelope(req,"failed",code="SNAPSHOT_UNAVAILABLE")
        if revision!=req["expected_revision"]:
            result=envelope(req,"conflict",revision,code="STALE_REVISION")
        else:
            # All commands must pass policy before constructing the backend.
            policy = self.command_approval.policy(principal,req["workspace_id"],workspace) if self.command_approval else workspace.policy
            missing = set()
            for step in req["payload"]["steps"]:
                try:
                    policy.check(step["argv"])
                except PolicyDenied:
                    command = step["argv"][0]
                    if not available_for_approval(command):
                        raise
                    policy.with_approved(policy.approved | {command}).check(step["argv"])
                    missing.add(command)
            if missing:
                result=envelope(req,"denied",revision,code="COMMAND_APPROVAL_REQUIRED")
                result["diagnostics"][0]["message"]="Request permission for: "+", ".join(sorted(missing))
                result["next_action"]="execute/authorize"
                return result
            try:
                backend=self.backend_factory(principal,req["workspace_id"],workspace)
            except (OSError,ResourceUnavailable,SandboxUnavailable):
                return envelope(req,"failed",revision,code="BACKEND_UNAVAILABLE")
            status,steps=run_batch(req,policy,backend)
            artifacts=[]
            rows=[]
            truncated=False
            for i,s in enumerate(steps):
                out,err=(v.encode("utf-8")[:100].decode("utf-8","ignore") for v in (s.stdout,s.stderr))
                cut=s.truncated or out!=s.stdout or err!=s.stderr
                truncated |= cut
                rows.append(dict(index=i,status=s.status,exit_code=s.exit_code,duration_ms=s.duration_ms,stdout=out,stderr=err,truncated=cut))
                artifacts.extend({k:a[k] for k in ("id","kind","size_bytes")} for a in s.artifacts)
            result=envelope(req,status,snapshot(workspace.root),code=("LOG_UNAVAILABLE" if any(s.log_error for s in steps) else "STEP_FAILED" if status!="ok" else None),data={"steps":rows},artifacts=artifacts,truncated=truncated)
        return result
