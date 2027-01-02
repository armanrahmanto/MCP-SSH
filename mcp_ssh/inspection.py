"""Bounded local source inspection, no persistent index or subprocess."""
import hashlib
import os
import re
import stat
from pathlib import Path
from .contracts import validate_request, ContractError
from .resources import ResourceUnavailable

SKIP={".git",".venv","venv","node_modules","target","__pycache__",".env"}
SUFFIX={".py",".rs",".js",".ts",".tsx",".jsx",".c",".h",".cpp",".hpp",".java",".kt",".mq4",".mq5",".mqh",".md",".toml",".json",".yaml",".yml",".go",".sql",".sh"}
MAX_FILE=256*1024

def read_source(root,relative):
    parts=Path(relative).parts
    if not parts or any(p in SKIP or p.startswith(".env") or p in ("..",".") for p in parts):
        raise PermissionError("source path denied")
    root=Path(root).resolve(strict=True)
    if Path(relative).is_absolute():
        raise PermissionError("absolute path denied")
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            nxt=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
            os.close(fd)
            fd=nxt
        filefd=os.open(parts[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
        with os.fdopen(filefd,"rb") as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size>MAX_FILE:
                raise ResourceUnavailable("unsupported source file")
            raw=stream.read(MAX_FILE+1)
            after=os.fstat(stream.fileno())
            if len(raw)>MAX_FILE or info.st_mtime_ns!=after.st_mtime_ns or info.st_ctime_ns!=after.st_ctime_ns:
                raise ResourceUnavailable("source changed or exceeds limit")
        if b"\x00" in raw:
            raise ValueError("binary source")
        return raw.decode("utf-8"),hashlib.sha256(raw).hexdigest()
    finally:
        os.close(fd)

def query(root,payload, *, skipped=None):
    """Internal helper; caller must authorize and lock workspace."""
    if payload.get("cursor") or payload.get("dependencies"):
        raise ContractError("cursor/dependency mode not implemented")
    matches=[]
    budget=8000
    def emit(path,lines,digest,start,end):
        nonlocal budget
        content="\n".join(lines[start-1:end])
        cost=len(content.encode("utf-8"))+len(path.encode("utf-8"))+200
        if cost>budget or len(matches)>=40:
            if skipped is None:
                raise ResourceUnavailable("result limit; narrow query or ranges")
            skipped.append(path)
            return
        budget-=cost
        matches.append(dict(path=path,start_line=start,end_line=end,content=content,sha256=digest))
    for item in payload.get("ranges",[]):
        path=item["path"]
        try:
            content,digest=read_source(root,path)
        except (OSError, ValueError, ResourceUnavailable):
            if skipped is None:
                raise
            skipped.append(path)
            continue
        lines=content.splitlines()
        start,end=item["start_line"],min(item["end_line"],len(lines))
        if start<=end:
            emit(path,lines,digest,start,end)
    symbols=payload.get("symbols",[])
    texts=payload.get("text",[])
    if symbols or texts:
        if any(len(s)>256 for s in symbols+texts):
            raise ContractError("query too long")
        pattern=re.compile("|".join(r"\b"+re.escape(s)+r"\b" for s in symbols)) if symbols else None
        count=total=0
        for directory,dirs,files in os.walk(root,followlinks=False):
            dirs[:]=sorted(d for d in dirs if not d.startswith(".") and d not in SKIP)
            count+=len(dirs)+len(files)
            if count>10000:
                if skipped is not None:
                    skipped.append("<search entry limit>")
                    return matches
                raise ResourceUnavailable("search entry limit")
            for name in sorted(files):
                if name.startswith(".") or Path(name).suffix.lower() not in SUFFIX:
                    continue
                path=str((Path(directory)/name).relative_to(root))
                try:
                    content,digest=read_source(root,path)
                except (OSError,UnicodeError,ValueError,ResourceUnavailable):
                    if skipped is not None:
                        skipped.append(path)
                    continue
                total+=len(content.encode("utf-8"))
                if total>16*1024*1024:
                    if skipped is not None:
                        skipped.append("<search byte limit>")
                        return matches
                    raise ResourceUnavailable("search byte limit")
                lines=content.splitlines()
                for i,line in enumerate(lines,1):
                    if any(t in line for t in texts) or (pattern and pattern.search(line)):
                        emit(path,lines,digest,i,i)
    return matches

def inspect_request(registry,principal,request):
    validate_request("inspect",request)
    workspace=registry.authorize(principal,request["workspace_id"])
    return {"matches":query(workspace.root,request["payload"])}
