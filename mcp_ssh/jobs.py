"""Single-server durable queue; interrupted work is never replayed automatically."""
import json
import sqlite3
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from .contracts import validate_request
from .response_data import validate_action_response

class Jobs:
    def __init__(self,registry,state,dispatch,artifacts):
        self.registry,self.dispatch,self.artifacts=registry,dispatch,artifacts
        root=Path(state).resolve(strict=True)
        if root.stat().st_mode & 0o077:
            raise PermissionError("private state required")
        self.db=root/"jobs.sqlite3"
        self.pool=ThreadPoolExecutor(max_workers=1)
        with closing(self.connect()) as db,db:
            db.execute("CREATE TABLE IF NOT EXISTS jobs (principal TEXT, workspace TEXT, id TEXT, state TEXT, request TEXT, artifact TEXT, PRIMARY KEY(principal,workspace,id))")
            db.execute("UPDATE jobs SET state='interrupted' WHERE state IN ('queued','running')")
    def connect(self):
        return sqlite3.connect(self.db,timeout=5)
    def worker(self,principal,wid,ident,req):
        key=(principal,wid,ident)
        with closing(self.connect()) as db,db:
            if not db.execute("UPDATE jobs SET state='running' WHERE principal=? AND workspace=? AND id=? AND state='queued'",key).rowcount:
                return
        state,artifact="failed",None
        try:
            p=req["payload"]
            execution=dict(req,action="run",request_id="job-"+__import__("hashlib").sha256(ident.encode()).hexdigest(),payload=dict(p["payload"],mode="sync"))
            result=self.dispatch(principal,p["operation"],execution)
            artifact=self.artifacts.save(principal,wid,json.dumps(result).encode())["id"]
            state="succeeded" if result["status"]=="ok" else "failed"
        except Exception:
            pass
        with closing(self.connect()) as db,db:
            db.execute("UPDATE jobs SET state=?,artifact=? WHERE principal=? AND workspace=? AND id=?",(state,artifact,*key))
    def run(self,principal,tool,req):
        validate_request("job",req)
        result=dict(version="1.0",request_id=req["request_id"],status="failed",revision=None,summary="failed",diagnostics=[],artifacts=[],truncated=False,next_action=None,data={},cursor=None)
        def done(status,summary,data=None):
            result.update(status=status,summary=summary,data=data or {})
            validate_action_response("job",req["action"],result)
            return result
        wid=req["workspace_id"]
        try:
            self.registry.authorize(principal,wid)
        except PermissionError:
            return done("denied","DENIED")
        action=req["action"]
        ident=req["request_id"] if action=="start" else req["payload"]["job_id"]
        key=(principal,wid,ident)
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT state,request,artifact FROM jobs WHERE principal=? AND workspace=? AND id=?",key).fetchone()
            if action=="start":
                body=json.dumps(req,sort_keys=True)
                if row and row[1]!=body:
                    return done("conflict","REPLAY_CONFLICT")
                if not row:
                    if db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]>=4096 or db.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0]>=2:
                        return done("failed","CAPACITY")
                    db.execute("INSERT INTO jobs VALUES (?,?,?,'queued',?,NULL)",(*key,body))
                    db.commit()
                    self.pool.submit(self.worker,principal,wid,ident,req)
                    return done("accepted","QUEUED",dict(job_id=ident,state="queued"))
            if not row:
                return done("failed","NOT_FOUND")
            state,_,artifact=row
            if action=="cancel":
                if state=="running":
                    return done("failed","RUNNING_CANCEL_UNAVAILABLE",dict(job_id=ident,state=state))
                if state=="queued":
                    db.execute("UPDATE jobs SET state='cancelled' WHERE principal=? AND workspace=? AND id=?",key)
                    state="cancelled"
            return done("ok","ok",dict(job_id=ident,state=state,result_artifact=artifact))
