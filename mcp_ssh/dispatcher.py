"""Internal synchronous execute dispatcher."""
import hashlib
from pathlib import Path
from .batch import run_batch
from .contracts import validate_request
from .response_data import validate_action_response
from .disk_guard import execution_lock
from .replay import ReplayConflict
from .revision import snapshot
from .resources import ResourceUnavailable

def envelope(req,status,revision=None,code=None,data=None,artifacts=None,truncated=False):
    result=dict(version="1.0",request_id=req["request_id"],status=status,revision=revision,
                summary=code or status,diagnostics=[] if not code else [dict(code=code,message=code,severity="error")],
                artifacts=artifacts or [],truncated=truncated,next_action=None,data=data or {},cursor=None)
    validate_action_response("execute","run",result)
    return result

class Dispatcher:
    def __init__(self, registry, ledger, lock_root, backend_factory):
        self.registry,self.ledger,self.lock_root,self.backend_factory=registry,ledger,Path(lock_root).resolve(strict=True),backend_factory
    def execute(self, principal, req):
        validate_request("execute",req)
        try:
            workspace=self.registry.authorize(principal,req["workspace_id"])
        except PermissionError:
            return envelope(req,"denied",code="DENIED")
        if req["payload"].get("mode","sync")!="sync":
            return envelope(req,"failed",code="INVALID_INPUT")
        lock=self.lock_root/hashlib.sha256(str(workspace.root).encode()).hexdigest()
        lock.mkdir(mode=0o700,exist_ok=True)
        try:
            with execution_lock(lock):
                return self._locked(principal,req,workspace)
        except ReplayConflict:
            return envelope(req,"conflict",code="REPLAY_CONFLICT")
        except ResourceUnavailable:
            return envelope(req,"failed",code="RESOURCE_LIMIT")
    def _locked(self,principal,req,workspace):
        previous=self.ledger.reserve(principal,"execute",req)
        if previous is not None:
            validate_action_response("execute","run",previous)
            return previous
        revision=snapshot(workspace.root)
        if revision!=req["expected_revision"]:
            result=envelope(req,"conflict",revision,code="STALE_REVISION")
        else:
            backend=self.backend_factory(principal,req["workspace_id"],workspace)
            status,steps=run_batch(req,workspace.policy,backend)
            artifacts=[]
            rows=[]
            truncated=False
            for i,s in enumerate(steps):
                out,err=s.stdout[:100],s.stderr[:100]
                cut=s.truncated or out!=s.stdout or err!=s.stderr
                truncated |= cut
                rows.append(dict(index=i,status=s.status,exit_code=s.exit_code,duration_ms=s.duration_ms,stdout=out,stderr=err,truncated=cut))
                artifacts.extend({k:a[k] for k in ("id","kind","size_bytes")} for a in s.artifacts)
            result=envelope(req,status,snapshot(workspace.root),code=("STEP_FAILED" if status!="ok" else None),data={"steps":rows},artifacts=artifacts,truncated=truncated)
        self.ledger.finish(principal,"execute",req,result)
        return result
