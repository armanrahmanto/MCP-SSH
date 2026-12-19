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

class ContextService:
    def __init__(self,registry,lock_root):
        self.registry=registry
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
                payload=req["payload"]
                if tool=="inspect":
                    data={"matches":query(root,payload,skipped=skipped)}
                    for match in data["matches"]:
                        match["content"]=redact(match["content"])
                else:
                    data=self.context(root,payload,skipped)
                if snapshot(root)!=before:
                    raise ResourceUnavailable("workspace changed")
                result.update(data=data,revision=before)
                if skipped:
                    result.update(status="partial",summary="SOURCE_SKIPPED")
                    result["diagnostics"].append(dict(code="SOURCE_SKIPPED",message=f"{len(skipped)} unreadable or unsupported source files",severity="warning"))
        except PermissionError:
            result.update(status="denied",summary="DENIED")
        except (OSError,ValueError,ResourceUnavailable):
            result.update(status="failed",summary="CONTEXT_UNAVAILABLE")
        validate_action_response(tool,req["action"],result)
        return result
    def context(self,root,payload,skipped):
        # Git status is deliberately conservative until trusted Git service exists.
        data=dict(head=None,dirty=True,rules=[],excerpts=[])
        budget=12000
        def add(path,content,key,digest=None):
            nonlocal budget
            content=redact(content)
            budget-=len(content.encode())+len(path.encode())+200
            if budget<0:
                raise ResourceUnavailable("context limit; narrow paths")
            item=dict(path=path,content=content)
            if digest is not None:
                item["sha256"]=digest
            data[key].append(item)
        if payload.get("include_rules",True):
            for path in ("AGENTS.md","PROJECT_STATE.md"):
                try:
                    content,_=read_source(root,path)
                except FileNotFoundError:
                    skipped.append(path)
                    continue
                add(path,content,"rules")
        for path in payload.get("paths",[]):
            content,digest=read_source(root,path)
            add(path,content,"excerpts",digest)
        if payload.get("queries"):
            for match in query(root,{"text":payload["queries"]},skipped=skipped):
                add(match["path"],f'{match["start_line"]}: {match["content"]}',"excerpts",match["sha256"])
        return data
