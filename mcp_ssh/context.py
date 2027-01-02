"""Aggregate project context under the same lock as batch execution."""
import hashlib
import os
from pathlib import Path
from .inspection import read_source,query
from .contracts import validate_request,ContractError
from .response_data import validate_action_response
from .disk_guard import execution_lock
from .revision import snapshot
from .resources import ResourceUnavailable
from .artifacts import redact
from .git_service import git_read_allowed

class ContextService:
    def __init__(self,registry,lock_root,git_adapter_factory=None):
        self.registry=registry
        self.git_adapter_factory=git_adapter_factory
        self.lock_root=Path(lock_root).resolve(strict=True)
        if self.lock_root.stat().st_uid!=os.getuid() or self.lock_root.stat().st_mode & 0o077:
            raise PermissionError("private lock root required")
    def run(self,principal,tool,req):
        validate_request(tool,req)
        if (tool,req["action"]) not in (("workspace","inspect"),("inspect","query")):
            raise ContractError("unsupported context action")
        result=dict(version="1.0",request_id=req["request_id"],status="ok",revision=None,
                    summary="ok",diagnostics=[],artifacts=[],truncated=False,next_action=None,data={},cursor=None)
        try:
            workspace=self.registry.authorize(principal,req["workspace_id"])
            root=workspace.root
            if self.lock_root.is_relative_to(root) or root.is_relative_to(self.lock_root):
                raise PermissionError("overlapping lock root")
            lock=self.lock_root/hashlib.sha256(str(root).encode()).hexdigest()
            lock.mkdir(mode=0o700,exist_ok=True)
            with execution_lock(lock):
                before=snapshot(root)
                skipped=[]
                notices=[]
                payload=req["payload"]
                if tool=="inspect":
                    data={"matches":query(root,payload,skipped=skipped)}
                    for match in data["matches"]:
                        match["content"]=redact(match["content"])
                else:
                    data=self.context(root,payload,skipped,notices)
                    if self.git_adapter_factory is not None and git_read_allowed(workspace):
                        try:
                            status=self.git_adapter_factory(principal,req["workspace_id"],workspace).status()
                            data.update(head=status["head"],dirty=status["dirty"])
                        except Exception:
                            notices.append(dict(code="GIT_STATUS_UNAVAILABLE",message="Git status could not be verified; use git/status to diagnose.",severity="warning"))
                    else:
                        notices.append(dict(code="GIT_STATUS_UNAVAILABLE",message="Git status not configured or not authorized.",severity="info"))
                if snapshot(root)!=before:
                    raise ResourceUnavailable("workspace changed")
                result.update(data=data,revision=before)
                result["diagnostics"].extend(notices)
                if skipped:
                    result.update(status="partial",summary="SOURCE_SKIPPED")
                    result["diagnostics"].append(dict(code="SOURCE_SKIPPED",message=f"{len(skipped)} source items omitted: unreadable, unsupported or context limit. Narrow paths or use inspect ranges.",severity="warning"))
        except PermissionError:
            result.update(status="denied",summary="DENIED")
        except (OSError,ValueError,ResourceUnavailable):
            result.update(status="failed",summary="CONTEXT_UNAVAILABLE")
        validate_action_response(tool,req["action"],result)
        return result
    def context(self,root,payload,skipped,notices):
        # Null means unknown; never present an unverified status as dirty or clean.
        data=dict(head=None,dirty=None,rules=[],excerpts=[])
        budget=12000
        def add(path,content,key,digest=None):
            nonlocal budget
            content=redact(content)
            cost=len(content.encode())+len(path.encode())+200
            if cost>budget:
                skipped.append(path)
                return
            budget-=cost
            item=dict(path=path,content=content)
            if digest is not None:
                item["sha256"]=digest
            data[key].append(item)
        if payload.get("include_rules",True):
            for path in ("AGENTS.md","PROJECT_STATE.md"):
                try:
                    content,_=read_source(root,path)
                except FileNotFoundError:
                    notices.append(dict(code="OPTIONAL_RULE_MISSING",message=f"{path} not present (optional)",severity="info"))
                    continue
                except (OSError, ValueError, ResourceUnavailable):
                    skipped.append(path)
                    continue
                add(path,content,"rules")
        for path in payload.get("paths",[]):
            try:
                content,digest=read_source(root,path)
            except (OSError, ValueError, ResourceUnavailable):
                skipped.append(path)
                continue
            add(path,content,"excerpts",digest)
        if payload.get("queries"):
            for match in query(root,{"text":payload["queries"]},skipped=skipped):
                add(match["path"],f'{match["start_line"]}: {match["content"]}',"excerpts",match["sha256"])
        return data
