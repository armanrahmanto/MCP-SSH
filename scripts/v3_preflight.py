#!/usr/bin/env python3
"""Owner-side read-only v3 migration inventory. No configuration or service changes."""
import argparse
import json
import os
from pathlib import Path
import pwd
import sqlite3
import stat

MIB=1024**2
OPTIONAL={"global_command_policy","host_diagnostics"}


def read_config(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"r",encoding="utf-8") as stream:
        info=os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=0
                or info.st_mode&0o022 or info.st_size>1024*1024):
            raise PermissionError("root-owned configuration required")
        config=json.load(stream)
    if not isinstance(config,dict) or not isinstance(config.get("workspaces"),dict) or not config["workspaces"]:
        raise ValueError("invalid configuration")
    return config


def compare(old,new):
    """Only optional v3 additions; no silently changed existing values."""
    if not isinstance(new,dict):
        return False
    if any(k not in new or new[k]!=v for k,v in old.items() if k!="workspaces"):
        return False
    if set(new)-set(old)-OPTIONAL or not isinstance(new.get("workspaces"),dict):
        return False
    if set(new["workspaces"])!=set(old["workspaces"]):
        return False
    for name,entry in old["workspaces"].items():
        candidate=new["workspaces"][name]
        if (not isinstance(entry,dict) or not isinstance(candidate,dict)
                or any(k not in candidate or candidate[k]!=v for k,v in entry.items())
                or set(candidate)-set(entry)-{"environment"}):
            return False
    return True


def ledger_counts(state,uid):
    path=state/"ledger"/"replay.sqlite3"
    info=path.lstat()
    directory=path.parent.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid!=uid
            or not stat.S_ISDIR(directory.st_mode) or directory.st_uid!=uid or directory.st_mode&0o077):
        raise PermissionError("invalid state ledger")
    # Do not instantiate the live server, acquire jobs lock or run schema migrations.
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        rows={name:count for name,count in db.execute("SELECT state,COUNT(*) FROM jobs GROUP BY state")}
        states={"queued","running","interrupted","succeeded","failed","cancelled"}
        if not rows.keys()<=states:
            raise ValueError("unknown job state")
        requests,pending=db.execute("SELECT COUNT(*),COUNT(*)-COUNT(response) FROM requests").fetchone()
        approvals=db.execute("SELECT COUNT(*) FROM command_approvals").fetchone()[0]
        return dict(job_counts=rows,requests=requests,pending_requests=pending,approval_records=approvals)
    finally:
        db.close()


def capacity(root):
    fs=os.statvfs(root)
    return dict(capacity_mib=fs.f_blocks*fs.f_frsize//MIB,
                available_mib=fs.f_bavail*fs.f_frsize//MIB,available_inodes=fs.f_favail)


def inventory(config,uid,candidate=None):
    blockers=[]
    report=dict(activation=False,scope="point_in_time_read_only",workspaces={},
                existing_global_policy="global_command_policy" in config,
                existing_host_diagnostics="host_diagnostics" in config,
                candidate_preserves_existing_fields=None)
    if candidate is not None:
        report["candidate_preserves_existing_fields"]=compare(config,candidate)
        if not report["candidate_preserves_existing_fields"]:
            blockers.append("CANDIDATE_CHANGED_EXISTING_CONFIGURATION")
    roots=[]
    for name,entry in config["workspaces"].items():
        item=dict(cache_configured="cache" in entry,postgres_configured="postgres" in entry,
                  environment_configured="environment" in entry)
        try:
            root=Path(entry["root"]).resolve(strict=True)
            stats=capacity(root)
            fs=os.statvfs(root)
            item.update(stats)
            bounded=(root.is_dir() and root!=Path("/") and root.is_mount()
                and root.stat().st_dev!=root.parent.stat().st_dev
                and fs.f_blocks*fs.f_frsize<=2*1024**3 and fs.f_bavail*fs.f_frsize>=64*MIB
                and stats["available_inodes"]>=128)
            item["volume_gate"]=bool(bounded)
            if not bounded:
                blockers.append("WORKSPACE_VOLUME_GATE:"+name)
            if any(root.is_relative_to(other) or other.is_relative_to(root) for other in roots):
                blockers.append("WORKSPACE_OVERLAP:"+name)
            roots.append(root)
        except (OSError,ValueError,KeyError,TypeError):
            item["volume_gate"]=False
            blockers.append("WORKSPACE_VOLUME_UNREADABLE:"+name)
        report["workspaces"][name]=item
    try:
        state=Path(config["state_directory"]).resolve(strict=True)
        info=state.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=uid or info.st_mode&0o077:
            raise PermissionError("invalid state directory")
        if any(state.is_relative_to(root) or root.is_relative_to(state) for root in roots):
            blockers.append("STATE_WORKSPACE_OVERLAP")
        report["state_capacity"]=capacity(state)
        if report["state_capacity"]["available_mib"]<64:
            blockers.append("STATE_FREE_SPACE_REVIEW")
        ledger=ledger_counts(state,uid)
        report["ledger"]=ledger
        counts=ledger["job_counts"]
        if counts.get("queued",0) or counts.get("running",0):
            blockers.append("ACTIVE_JOBS")
        if counts.get("interrupted",0) or ledger["pending_requests"]:
            blockers.append("UNRESOLVED_OPERATIONS_REVIEW")
        if ledger["requests"]>=4096 or sum(counts.values())>=256:
            blockers.append("LEDGER_CAPACITY")
    except (OSError,ValueError,KeyError,TypeError,sqlite3.Error):
        blockers.append("STATE_OR_LEDGER_UNREADABLE")
    try:
        delegated=Path(config["delegated_root"]).resolve(strict=True)
        if not delegated.is_dir() or any(delegated.is_relative_to(root) or root.is_relative_to(delegated) for root in roots):
            blockers.append("DELEGATION_PATH_REVIEW")
    except (OSError,ValueError,KeyError,TypeError):
        blockers.append("DELEGATION_PATH_UNREADABLE")
    report["blockers"]=blockers
    report["status"]="review_required" if blockers else "inventory_ok_not_cutover_approval"
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config",help="existing owner-controlled config")
    parser.add_argument("--candidate",help="optional proposed config, no changes made")
    parser.add_argument("--service-user",default="mcpdev",help="existing daemon identity")
    args=parser.parse_args()
    try:
        config=read_config(args.config)
        candidate=read_config(args.candidate) if args.candidate else None
        result=inventory(config,pwd.getpwnam(args.service_user).pw_uid,candidate)
    except (OSError,ValueError,KeyError,TypeError):
        result={"activation":False,"status":"review_required","blockers":["CONFIG_OR_IDENTITY_UNAVAILABLE"]}
    print(json.dumps(result,indent=2,sort_keys=True))
    return 2 if result["blockers"] else 0


if __name__=="__main__":
    raise SystemExit(main())
