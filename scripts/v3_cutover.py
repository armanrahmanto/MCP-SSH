#!/usr/bin/env python3
"""Owner-only code cutover for the existing MCP tunnel; never replace state/config."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
from contextlib import closing

from scripts.v3_preflight import inventory, read_config

LIVE=Path("/opt/mcp-ssh-v2-stage")
UNIT="mcp-tunnel.service"
USER="mcpdev"
PYTHON="/home/mcpdev/.venv/bin/python3"
BASE=Path("/var/backups")
RUNTIME_DIRS=("mcp_ssh","schemas")


def run(*args, **kwargs):
    return subprocess.run(args,check=True,timeout=120,**kwargs)


def show(prop):
    return run("systemctl","show",UNIT,"--property="+prop,"--value",capture_output=True,text=True).stdout.strip()


def trusted_dir(path):
    info=path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022:
        raise PermissionError("owner-controlled release/backup directory required")


def source_files(root):
    """Compare deployed source, independent of generated interpreter caches."""
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise ValueError("unexpected release directory")
    entries={}
    for path in root.rglob("*"):
        rel=path.relative_to(root)
        if "__pycache__" in rel.parts or path.suffix==".pyc":
            continue
        info=path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("unexpected release entry")
        entries[str(rel)]=path.read_bytes()
    return entries


def verify_runtime(live, previous):
    for name in RUNTIME_DIRS:
        if source_files(live/name)!=source_files(previous/name):
            raise RuntimeError("installed previous runtime differs: "+name)


def copy_runtime(source, dest, prefix=""):
    for name in RUNTIME_DIRS:
        files=source_files(source/name)
        if not files or (name=="schemas" and not {"protocol.json","response-data.json"}<=files.keys()):
            raise RuntimeError("incomplete runtime: "+name)
        target=dest/(prefix+name)
        shutil.copytree(source/name,target,ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
        if source_files(target)!=files:
            raise RuntimeError("runtime copy differs: "+name)


def swap_runtime(live, stage, moved):
    for name in RUNTIME_DIRS:
        os.rename(live/name,stage/("previous-"+name))
        moved.append(name)
        os.rename(stage/name,live/name)


def restore_runtime(live, stage, moved):
    for name in reversed(moved):
        if (live/name).exists():
            os.rename(live/name,stage/("failed-"+name))
        os.rename(stage/("previous-"+name),live/name)


def check_ledger(db, expected, interrupted):
    pending=db.execute("SELECT workspace,id FROM requests WHERE response IS NULL").fetchall()
    if len(pending)!=len(expected) or set(pending)!=expected:
        raise RuntimeError("pending receipt set changed; owner review required")
    if db.execute("SELECT 1 FROM jobs WHERE state IN ('queued','running')").fetchone():
        raise RuntimeError("active job; do not stop service")
    actual=db.execute("SELECT workspace,id FROM jobs WHERE state='interrupted'").fetchall()
    if len(actual)!=len(interrupted) or set(actual)!=interrupted:
        raise RuntimeError("interrupted job set changed; explicit owner reconciliation required")


def ledger(state, expected, interrupted=frozenset()):
    with closing(sqlite3.connect((state/"ledger/replay.sqlite3").resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
        db.execute("BEGIN")
        check_ledger(db, expected, interrupted)
        return {name:db.execute("SELECT COUNT(*) FROM "+name).fetchone()[0]
                for name in ("requests","command_approvals","jobs")}


def reconcile_cutover_jobs(state, expected, interrupted):
    """Called as service user, only after verified offline backup."""
    from mcp_ssh.jobs import reconcile_interrupted
    with closing(sqlite3.connect(state/"ledger/replay.sqlite3", timeout=3)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        check_ledger(db, expected, interrupted)
        for workspace, job_id in sorted(interrupted):
            principal, = db.execute("SELECT principal FROM jobs WHERE workspace=? AND id=?", (workspace,job_id)).fetchone()
            reconcile_interrupted(db, principal, workspace, job_id, "owner-cutover")
        check_ledger(db, expected, set())


def broker_idle():
    for directory in (Path("/var/lib/mcp-ssh-admin/results"),Path("/var/lib/mcp-ssh-host-admin/receipts")):
        if directory.exists():
            for path in directory.glob("*.json"):
                if json.loads(path.read_text()).get("state") in ("running","uncertain"):
                    raise RuntimeError("administration broker requires reconciliation")


def steps_idle(path):
    if any(p.is_dir() for p in path.iterdir()) or (path/"cgroup.procs").read_text().strip():
        raise RuntimeError("step cgroups exist; wait for jobs/requests to finish")


def install_marker(sha):
    with tempfile.NamedTemporaryFile(mode="w",dir=LIVE,prefix=".v3-revision-",delete=False) as f:
        temp=Path(f.name)
        f.write(sha+"\n")
        f.flush()
        os.fsync(f.fileno())
        os.fchmod(f.fileno(),0o644)
    os.replace(temp,LIVE/"REVISION")


def verify_upgrade_policy(report, upgrade):
    active = report["existing_global_policy"] or report["existing_host_diagnostics"]
    if active and not upgrade:
        raise RuntimeError("existing policy requires explicit owner upgrade mode")
    if upgrade and not active:
        raise RuntimeError("upgrade mode requires an existing V3 policy")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate",type=Path)
    parser.add_argument("previous",type=Path)
    parser.add_argument("candidate_sha")
    parser.add_argument("previous_sha")
    parser.add_argument("--retain-pending",nargs=2,action="append",default=[],metavar=("WORKSPACE","ID"))
    parser.add_argument("--reconcile-interrupted", nargs=2, action="append", default=[], metavar=("WORKSPACE","JOB_ID"), help="explicitly acknowledge unknown outcomes after verified offline backup; preserve pending receipts")
    parser.add_argument("--upgrade-existing-policy", action="store_true", help="owner-approved code-only upgrade preserving the active V3 configuration byte for byte")
    parser.add_argument("--apply",action="store_true",required=True,help="owner confirms quiet maintenance period and independent recovery access")
    args=parser.parse_args()
    if os.geteuid()!=0 or not all(re.fullmatch(r"[0-9a-f]{40}",s) for s in (args.candidate_sha,args.previous_sha)):
        raise PermissionError("root and exact release SHAs required")
    import pwd
    uid=pwd.getpwnam(USER).pw_uid
    trusted_dir(LIVE)
    for root,sha in ((args.candidate,args.candidate_sha),(args.previous,args.previous_sha)):
        trusted_dir(root)
        if run("git","-C",str(root),"rev-parse","HEAD",capture_output=True,text=True).stdout.strip()!=sha:
            raise RuntimeError("checkout mismatch")
        if run("git","-C",str(root),"status","--porcelain","--untracked-files=all",capture_output=True,text=True).stdout.strip():
            raise RuntimeError("checkout not clean")
    if (LIVE/"REVISION").read_text().strip()!=args.previous_sha:
        raise RuntimeError("installed revision changed")
    verify_runtime(LIVE,args.previous)
    launcher=Path("/home/mcpdev/server.py")
    if not launcher.is_file() or str(LIVE) not in launcher.read_text():
        raise RuntimeError("verify actual launcher location before cutover")
    if show("User")!=USER or show("ActiveState")!="active" or show("KillMode")!="control-group":
        raise RuntimeError("unexpected service state/identity")
    cfg=LIVE/"mcp-tunnel.json"
    config=read_config(cfg)
    state=Path(config["state_directory"]).resolve(strict=True)
    expected={tuple(x) for x in args.retain_pending}
    if len(expected)!=len(args.retain_pending):
        raise ValueError("duplicate pending receipt")
    interrupted={tuple(x) for x in args.reconcile_interrupted}
    if len(interrupted)!=len(args.reconcile_interrupted):
        raise ValueError("duplicate interrupted job")
    report=inventory(config,uid)
    if set(report["blockers"])-{"UNRESOLVED_OPERATIONS_REVIEW"}:
        raise RuntimeError("preflight blockers: "+str(report["blockers"]))
    verify_upgrade_policy(report, args.upgrade_existing_policy)
    if args.upgrade_existing_policy:
        if args.candidate_sha == args.previous_sha:
            raise RuntimeError("candidate already installed")
        run("git","-C",str(args.candidate),"merge-base","--is-ancestor",args.previous_sha,args.candidate_sha)
    original_cfg=cfg.read_bytes()
    ledger(state,expected,interrupted)
    broker_idle()
    steps_idle(Path(config["delegated_root"]))
    trusted_dir(BASE)
    fs=os.statvfs(state)
    used=(fs.f_blocks-fs.f_bfree)*fs.f_frsize
    if shutil.disk_usage(BASE).free<2*used+64*1024**2:
        raise RuntimeError("insufficient backup/restore space")
    backup=Path(tempfile.mkdtemp(prefix="mcp-ssh-v3-",dir=BASE))
    # Separate staging directory on same filesystem as live package; no dependency downloads.
    stage=Path(tempfile.mkdtemp(prefix=".mcp-ssh-v3-",dir=LIVE))
    stage.chmod(0o755)
    copy_runtime(args.candidate,stage)
    for p in stage.rglob("*"):
        info=p.lstat()
        if info.st_uid!=0 or info.st_mode&0o022 or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise RuntimeError("untrusted staged runtime")
    # Import only, not live state or config. Workdir is stage.
    run("runuser","-u",USER,"--",PYTHON,"-B","-c","import mcp_ssh.__main__",cwd=stage)
    print("Protected backup:",backup,flush=True)
    stopped=False
    moved=[]
    started_candidate=False
    try:
        # Recheck immediately before stop. Owner must pause all MCP requests.
        ledger(state,expected,interrupted)
        broker_idle()
        steps_idle(Path(config["delegated_root"]))
        run("systemctl","stop",UNIT)
        stopped=True
        if show("ActiveState")!="inactive":
            raise RuntimeError("service did not stop cleanly")
        counts=ledger(state,expected,interrupted)
        broker_idle()
        if cfg.read_bytes()!=original_cfg:
            raise RuntimeError("configuration changed")
        # Preserve whole state, SQLite sidecars, config, marker, launcher and unit definition.
        shutil.copy2(cfg,backup/"mcp-tunnel.json")
        shutil.copy2(LIVE/"REVISION",backup/"REVISION")
        launcher=Path("/home/mcpdev/server.py")
        if not launcher.is_file() or str(LIVE) not in launcher.read_text():
            raise RuntimeError("verify actual launcher location before cutover")
        shutil.copy2(launcher,backup/"server.py")
        verify_runtime(LIVE,args.previous)
        copy_runtime(LIVE,backup,prefix="previous-")
        with (backup/"unit.txt").open("w") as f:
            run("systemctl","cat",UNIT,stdout=f)
        run("tar","--one-file-system","--acls","--xattrs","-cpf",str(backup/"state.tar"),"-C",str(state),".")
        # Restore to protected test directory, integrity check; never restore over live data.
        restored=backup/"restore-test"
        restored.mkdir(mode=0o700)
        run("tar","--acls","--xattrs","-xpf",str(backup/"state.tar"),"-C",str(restored))
        if ledger(restored,expected,interrupted)!=counts:
            raise RuntimeError("state backup verification failed")
        with closing(sqlite3.connect((restored/"ledger/replay.sqlite3").resolve().as_uri()+"?mode=ro",uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]:
                raise RuntimeError("backup SQLite integrity failure")
        shutil.rmtree(restored)
        if interrupted:
            if show("ActiveState")!="inactive" or show("MainPID")!="0" or show("ControlPID")!="0":
                raise RuntimeError("service still has processes")
            delegated=Path(config["delegated_root"])
            if delegated.exists():
                steps_idle(delegated)
            # Use service identity for SQLite writes; keep verified pre-recovery backup.
            run("runuser","-u",USER,"--",PYTHON,"-B","-c",
                "import json,sys; from pathlib import Path; from scripts.v3_cutover import reconcile_cutover_jobs; reconcile_cutover_jobs(Path(sys.argv[1]), {tuple(x) for x in json.loads(sys.argv[2])}, {tuple(x) for x in json.loads(sys.argv[3])})",
                str(state),json.dumps(sorted(expected)),json.dumps(sorted(interrupted)),cwd=args.candidate)
            if ledger(state,expected)!=counts:
                raise RuntimeError("reconciliation altered ledger counts")
            print("Interrupted jobs reconciled; pending receipts retained:",sorted(interrupted),flush=True)
        # Policy and workspace mounts are untouched. Preserve both runtime directories.
        swap_runtime(LIVE,stage,moved)
        install_marker(args.candidate_sha)
        if cfg.read_bytes()!=original_cfg:
            raise RuntimeError("configuration changed at cutover")
        print("Backup verified; previous runtime directories in:",stage,flush=True)
        started_candidate=True
        run("systemctl","start",UNIT)
        if show("ActiveState")!="active":
            raise RuntimeError("candidate service not active")
        stopped=False
        print("V3 service active; unchanged legacy configuration. Refresh connector and verify all workspaces.",flush=True)
    except BaseException:
        if moved and not started_candidate:
            # Candidate never started: no candidate state changes possible.
            restore_runtime(LIVE,stage,moved)
            install_marker(args.previous_sha)
        if stopped and not started_candidate:
            run("systemctl","start",UNIT)
        if started_candidate:
            # No automatic rollback after potential accepted work; operator reconciles first.
            print("Candidate start attempted: reconcile receipts/jobs before rollback. Do not restore stale state.",flush=True)
        raise


if __name__=="__main__":
    main()
