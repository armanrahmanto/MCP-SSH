"""Structured edit transaction core; caller owns authorization, lock and replay."""
import hashlib
import os
import tempfile
from pathlib import Path
from .contracts import validate_request,ContractError
from .revision import snapshot
from .batch import run_batch
from .command_policy import PolicyDenied
from .resources import ResourceUnavailable

class PatchRejected(ContractError):
    """Known pre-write rejection; no edit has been applied."""

def _prepare(root,req,policy,profiles):
    if req["action"]!="dry_run" and snapshot(root)!=req["expected_revision"]:
        raise PatchRejected("STALE_REVISION")
    payload=req["payload"]
    edits=payload.get("edits")
    if edits is None:
        raise PatchRejected("UNIFIED_DIFF_UNAVAILABLE")
    hashes=payload["expected_hashes"]
    if set(edits)!=set(hashes):
        raise PatchRejected("HASH_PATH_MISMATCH")
    profile=payload.get("validation_profile")
    if profile and profile not in profiles:
        raise PatchRejected("UNKNOWN_VALIDATION_PROFILE")
    steps=profiles[profile] if profile else None
    if steps:
        for step in steps:
            policy.check(step["argv"])
    old={}
    for name,value in edits.items():
        path=root/name
        parts=Path(name).parts
        if not parts or str(Path(name))!=name or Path(name).is_absolute() or any(p in (".git","..") or p.startswith(".env") for p in parts):
            raise PatchRejected("PROTECTED_PATH")
        if path.parent.resolve(strict=True)!=path.parent or path.is_symlink():
            raise PatchRejected("PROTECTED_PATH")
        if path.exists():
            if not path.is_file() or path.stat().st_nlink!=1 or path.stat().st_size>262144:
                raise PatchRejected("UNSUPPORTED_FILE")
            raw=path.read_bytes()
            mode=path.stat().st_mode & 0o777
        else:
            raw,mode=None,0o644
        if (hashlib.sha256(raw).hexdigest() if raw is not None else None)!=hashes[name]:
            raise PatchRejected("HASH_MISMATCH")
        old[name]=(raw,mode)
    return edits,old,steps

def apply_edits(root,req,policy,backend,profiles):
    validate_request("patch",req)
    root=Path(root).resolve(strict=True)
    # Known rejections before writes are ordinary completed failures, never
    # ambiguous interrupted mutations. Do not expose raw paths or exceptions.
    try:
        edits,old,steps=_prepare(root,req,policy,profiles)
    except (PatchRejected,PolicyDenied,OSError,ResourceUnavailable) as exc:
        code=(str(exc) if isinstance(exc,PatchRejected) else
              "POLICY_DENIED" if isinstance(exc,PolicyDenied) else
              "RESOURCE_LIMIT" if isinstance(exc,ResourceUnavailable) else "PATH_UNAVAILABLE")
        status=("conflict" if code in ("STALE_REVISION","HASH_MISMATCH") else
                "denied" if code in ("PROTECTED_PATH","POLICY_DENIED") else "failed")
        return {"status":status,"changed_paths":[],"rollback":"not_needed","code":code}
    if req["action"]=="dry_run":
        return {"status":"ok","changed_paths":list(edits),"rollback":"not_needed"}
    def write(name,raw,mode):
        path=root/name
        if raw is None:
            path.unlink(missing_ok=True)
            return
        fd,tmp=tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd,"wb") as f:
                f.write(raw)
                os.fchmod(f.fileno(),mode)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp,path)
        finally:
            Path(tmp).unlink(missing_ok=True)
    changed=[]
    results=[]
    try:
        for name,value in edits.items():
            write(name,value.encode("utf-8") if value is not None else None,old[name][1])
            changed.append(name)
        if steps:
            execution=dict(version="1.0",workspace_id=req["workspace_id"],request_id=req["request_id"],action="run",expected_revision=snapshot(root),payload={"steps":steps})
            status,results=run_batch(execution,policy,backend)
            if status!="ok":
                raise RuntimeError("validation failed")
        return {"status":"ok","changed_paths":changed,"rollback":"not_needed","steps":results}
    except Exception:
        rollback="completed"
        for name in reversed(changed):
            try:
                expected=edits[name]
                path=root/name
                if path.is_symlink() or path.parent.resolve(strict=True)!=path.parent:
                    raise RuntimeError("path changed")
                current=path.read_bytes() if path.exists() else None
                if current!=(expected.encode("utf-8") if expected is not None else None):
                    raise RuntimeError("edit changed during validation")
                write(name,*old[name])
            except Exception:
                rollback="failed"
        return {"status":"failed" if rollback=="completed" else "partial","changed_paths":changed,"rollback":rollback,"steps":results}
