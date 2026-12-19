"""Local checkpoints; optional explicitly mapped memory synchronization."""
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from .revision import snapshot
from .artifacts import redact
from .disk_guard import execution_lock
from .contracts import validate_request
from .response_data import validate_action_response

class Checkpoints:
    def __init__(self,registry,state,lock_root,memory=None,projects=None):
        self.registry,self.memory,self.projects=registry,memory,projects or {}
        state=Path(state).resolve(strict=True)
        if state.stat().st_mode & 0o077:
            raise PermissionError("private state required")
        self.db=state/"checkpoints.sqlite3"
        self.locks=Path(lock_root).resolve(strict=True)
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("CREATE TABLE IF NOT EXISTS checkpoints (principal TEXT, workspace TEXT, id TEXT, revision TEXT, body TEXT, digest TEXT, PRIMARY KEY(principal,workspace,id))")
    def run(self,principal,tool,req):
        validate_request("checkpoint",req)
        result=dict(version="1.0",request_id=req["request_id"],status="failed",revision=None,summary="failed",diagnostics=[],artifacts=[],truncated=False,next_action=None,data={},cursor=None)
        def done(status,summary,data=None,revision=None):
            result.update(status=status,summary=summary,data=data or {},revision=revision)
            validate_action_response("checkpoint",req["action"],result)
            return result
        wid=req["workspace_id"]
        try:
            root=self.registry.authorize(principal,wid).root
        except PermissionError:
            return done("denied","DENIED")
        if self.locks.is_relative_to(root) or self.db.is_relative_to(root):
            return done("denied","STATE_OVERLAP")
        lock=self.locks/hashlib.sha256(str(root).encode()).hexdigest()
        lock.mkdir(mode=0o700,exist_ok=True)
        with execution_lock(lock),closing(sqlite3.connect(self.db)) as db,db:
            p=req["payload"]
            if req["action"]=="load":
                row=db.execute("SELECT revision,body FROM checkpoints WHERE principal=? AND workspace=? AND (? IS NULL OR id=?) ORDER BY rowid DESC LIMIT 1",(principal,wid,p.get("checkpoint_id"),p.get("checkpoint_id"))).fetchone()
                return done("ok","ok",json.loads(row[1]),row[0]) if row else done("failed","NOT_FOUND")
            ident=req["request_id"]
            digest=hashlib.sha256(json.dumps(req,sort_keys=True).encode()).hexdigest()
            row=db.execute("SELECT revision,body,digest FROM checkpoints WHERE principal=? AND workspace=? AND id=?",(principal,wid,ident)).fetchone()
            if row:
                if row[2]!=digest:
                    return done("conflict","REPLAY_CONFLICT")
                data=json.loads(row[1])
                return done("partial" if data["memory_sync"] in ("failed","pending") else "ok","REPLAY",data,row[0])
            rev=snapshot(root)
            if rev!=req["expected_revision"]:
                return done("conflict","STALE_REVISION",revision=rev)
            if db.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0]>=4096:
                return done("failed","CAPACITY")
            data=dict(p,checkpoint_id=ident,memory_sync="pending" if self.memory and wid in self.projects else "disabled")
            data=json.loads(redact(json.dumps(data,ensure_ascii=False)))
            if len(json.dumps(data).encode())>8000:
                return done("failed","CHECKPOINT_TOO_LARGE")
            db.execute("INSERT INTO checkpoints VALUES (?,?,?,?,?,?)",(principal,wid,ident,rev,json.dumps(data),digest))
            db.commit()
            if data["memory_sync"]=="pending":
                try:
                    self.memory(self.projects[wid],ident,rev,data)
                    data["memory_sync"]="ok"
                except Exception:
                    data["memory_sync"]="failed"
                db.execute("UPDATE checkpoints SET body=? WHERE principal=? AND workspace=? AND id=?",(json.dumps(data),principal,wid,ident))
            return done("partial" if data["memory_sync"]=="failed" else "ok","SAVED",data,rev)
