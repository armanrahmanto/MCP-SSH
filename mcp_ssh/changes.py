"""Patch and validation service using existing registry, lock, ledger and batch."""
import hashlib
from contextlib import nullcontext
from pathlib import Path
from .contracts import validate_request,ContractError
from .response_data import validate_action_response
from .disk_guard import execution_lock
from .revision import snapshot
from .patch import apply_edits
from .batch import run_batch
from .replay import ReplayConflict
from .artifacts import redact
from .resources import ResourceUnavailable
from .command_policy import PolicyDenied
from .sandbox import SandboxUnavailable

class ChangeService:
    def __init__(self,registry,ledger,lock_root,backend_factory,profiles,*,defaults=None):
        self.registry,self.ledger=registry,ledger
        self.lock_root=Path(lock_root).resolve(strict=True)
        self.backend_factory,self.profiles=backend_factory,profiles
        self.defaults=dict(defaults or {})
    def resolve_profile(self,alias,requested=None):
        profiles=self.profiles.get(alias,{})
        if requested is not None and (requested != "auto" or requested in profiles):
            return requested
        default = self.defaults.get(alias)
        if default is not None:
            return default  # Invalid owner defaults must fail closed, not silently fall back.
        return next(iter(profiles)) if len(profiles)==1 else None
    def run(self,principal,tool,req,*,locked=False):
        validate_request(tool,req)
        if tool not in ("patch","validate"):
            raise ContractError("unsupported tool")
        result=dict(version="1.0",request_id=req["request_id"],status="failed",revision=None,
                    summary="failed",diagnostics=[],artifacts=[],truncated=False,next_action=None,data={},cursor=None)
        def finish(status,code,data=None,revision=None):
            result.update(status=status,summary=code,revision=revision,data=data or {})
            validate_action_response(tool,req["action"],result)
            return result
        try:
            workspace=self.registry.authorize(principal,req["workspace_id"])
            root=workspace.root
            if self.lock_root.is_relative_to(root) or root.is_relative_to(self.lock_root):
                raise PermissionError("overlapping state")
            lock=self.lock_root/hashlib.sha256(str(root).encode()).hexdigest()
            lock.mkdir(mode=0o700,exist_ok=True)
            with nullcontext() if locked else execution_lock(lock):
                dry=req["action"]=="dry_run"
                if not dry:
                    previous=self.ledger.reserve(principal,tool,req)
                    if previous is not None:
                        validate_action_response(tool,req["action"],previous)
                        return previous
                patch_validated=False
                try:
                    try:
                        rev=snapshot(root)
                    except (OSError,ResourceUnavailable):
                        finish("failed","SNAPSHOT_UNAVAILABLE")
                        if not dry:
                            self.ledger.finish(principal,tool,req,result)
                        return result
                    profiles=self.profiles.get(req["workspace_id"],{})
                    payload=dict(req["payload"])
                    if tool=="validate":
                        selected=self.resolve_profile(req["workspace_id"],payload.get("profile"))
                        if selected is not None:
                            payload["profile"]=selected
                        else:
                            payload.pop("profile",None)
                    if not dry and rev!=req["expected_revision"]:
                        finish("conflict","STALE_REVISION",revision=rev)
                    elif tool=="validate" and payload.get("mode","sync")!="sync":
                        finish("failed","ASYNC_UNAVAILABLE",revision=rev)
                    elif (tool=="validate" and "profile" not in payload) or ((profile := payload.get("profile",payload.get("validation_profile"))) is not None and profile not in profiles):
                        finish("failed","VALIDATION_PROFILE_REQUIRED" if tool=="validate" and "profile" not in payload else "UNKNOWN_VALIDATION_PROFILE",revision=rev)
                        result["diagnostics"]=[dict(code="AVAILABLE_PROFILES",message="Configured profiles: "+", ".join(sorted(profiles)) if profiles else "No profile configured; ask workspace owner to configure validation",severity="error")]
                        result["next_action"]="git/development_status"
                    else:
                        try:
                            if tool=="validate":
                                for step in profiles[payload["profile"]]:
                                    workspace.policy.check(step["argv"])
                            if tool=="validate" and not payload.get("force",False):
                                receipt=next((r for r in self.ledger.validation_receipts(principal,req["workspace_id"],rev) if r["profile"]==payload["profile"]),None)
                                if receipt and snapshot(root)==rev:
                                    finish("ok","VALIDATION_REUSED",{"reused":True,"receipt":receipt},rev)
                                    self.ledger.finish(principal,tool,req,result,validation_profile=payload["profile"])
                                    return result
                            backend=None if dry else self.backend_factory(principal,req["workspace_id"],workspace)
                        except (PolicyDenied,ResourceUnavailable,SandboxUnavailable,OSError) as exc:
                            finish("denied" if isinstance(exc,PolicyDenied) else "failed",
                                   "POLICY_DENIED" if isinstance(exc,PolicyDenied) else "BACKEND_UNAVAILABLE",revision=rev)
                            if not dry:
                                self.ledger.finish(principal,tool,req,result)
                            return result
                        # Formal validation must not reuse writable execution artifacts.
                        isolated = (not dry and workspace.cache is not None and
                                    (tool == "validate" or payload.get("validation_profile")))
                        with backend.clean_validation() if isolated else nullcontext():
                            if tool=="patch":
                                change=apply_edits(root,req,workspace.policy,backend,profiles)
                                status=change["status"]
                                data={k:change[k] for k in ("changed_paths","rollback")}
                                steps=change.get("steps",[])
                                patch_validated=bool(steps) and status=="ok"
                            else:
                                execution=dict(req,action="run",payload={"steps":profiles[payload["profile"]]})
                                status,steps=run_batch(execution,workspace.policy,backend)
                                data={"steps":[]}
                        for i,s in enumerate(steps):
                            out,err=(redact(v).encode()[:512].decode("utf-8","ignore") for v in (s.stdout,s.stderr))
                            cut=s.truncated or out!=s.stdout or err!=s.stderr
                            result["artifacts"].extend({k:a[k] for k in ("id","kind","size_bytes")} for a in s.artifacts)
                            if tool=="validate":
                                data["steps"].append(dict(index=i,status=s.status,exit_code=s.exit_code,duration_ms=s.duration_ms,stdout=out,stderr=err,truncated=cut))
                            elif s.status!="ok":
                                result["diagnostics"].append(dict(code="STEP_FAILED",message=(err or out or s.status),severity="error"))
                            if cut:
                                result["diagnostics"].append(dict(code="OUTPUT_LIMIT",message=f"Step {i} output shortened",severity="warning"))
                        code=change.get("code") if tool=="patch" else None
                        finish(status,"ok" if status=="ok" else code or "CHANGE_FAILED",data,rev if code else snapshot(root))
                except Exception:
                    # Unknown side effects: leave reservation pending.
                    return finish("failed","RECONCILIATION_REQUIRED")
                if not dry:
                    self.ledger.finish(principal,tool,req,result,patch_validated=patch_validated,validation_profile=payload.get("profile",payload.get("validation_profile")))
                return result
        except PermissionError:
            return finish("denied","DENIED")
        except ReplayConflict:
            return finish("conflict","REPLAY_CONFLICT")
        except (OSError,ResourceUnavailable,ValueError):
            return finish("failed","CHANGE_UNAVAILABLE")
