"""Owner-installed socket broker for exact, audited non-production service restarts.

No shell, caller argv, arbitrary service discovery, deployment or package operations.
The MCP daemon remains non-root. Reuse the workspace broker's bounded framing.
"""
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import struct
import tempfile
import time

from .workspace_admin import REQUEST, receive, send, trusted_json

ROOT = Path("/var/lib/mcp-ssh-host-admin")
SOCKET = "/run/mcp-ssh-host-admin.sock"
# Initial rollout is deliberately restricted to named dev/staging/test services.
UNIT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}-(?:dev|stage|test)\.service")
MAX_RECEIPTS = 256
STATES = {"running", "ready", "failed", "uncertain"}


def trusted_dir(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise PermissionError("owner-controlled directory required")
    return path


def catalog():
    root = trusted_dir(ROOT)
    entries = trusted_json(root / "approved.json")
    if (not isinstance(entries, list) or len(entries)>32
            or any(not isinstance(x,str) or not UNIT.fullmatch(x) for x in entries)
            or len(entries)!=len(set(entries))):
        raise ValueError("invalid restart catalog")
    return entries


def receipts():
    return trusted_dir(trusted_dir(ROOT) / "receipts")


def status(operation_id):
    if not isinstance(operation_id,str) or not REQUEST.fullmatch(operation_id):
        raise ValueError("invalid operation id")
    try:
        record = trusted_json(receipts() / (operation_id+".json"))
    except FileNotFoundError:
        return {"operation_id":operation_id,"state":"not_found"}
    if (not isinstance(record,dict) or set(record)!={"operation_id","service","state","updated_at"}
            or record["operation_id"]!=operation_id or not isinstance(record["service"],str)
            or not UNIT.fullmatch(record["service"]) or record["state"] not in STATES
            or type(record["updated_at"]) is not int):
        raise ValueError("invalid restart receipt")
    return record


def save(operation_id, service, state):
    path = receipts()
    data = dict(operation_id=operation_id, service=service, state=state, updated_at=int(time.time()))
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w",dir=path,delete=False) as stream:
            temp=Path(stream.name)
            json.dump(data,stream)
            stream.flush()
            os.fchmod(stream.fileno(),0o644)
            os.fsync(stream.fileno())
        os.replace(temp,path/(operation_id+".json"))
        fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return data


def invocation(service):
    from .host import capture
    code, output = capture(("/usr/bin/systemctl","--no-pager","--no-ask-password","show",
        "--property=Id,LoadState,ActiveState,User,InvocationID","--",service))
    if code!="OK":
        return None
    props=dict(line.split("=",1) for line in output.splitlines() if "=" in line)
    value=props.get("InvocationID","")
    user=props.get("User","")
    try:
        uid=pwd.getpwnam(user).pw_uid if not user.isdecimal() else int(user)
    except KeyError:
        return None
    if (props.get("Id")!=service or props.get("LoadState")!="loaded"
            or props.get("ActiveState")!="active" or uid<=0
            or not re.fullmatch(r"[a-f0-9]{32}",value) or value=="0"*32):
        return None
    return value


def restart(service):
    from .host import capture
    before=invocation(service)
    if before is None:
        return "failed"  # no mutation attempted
    code,_=capture(("/usr/bin/systemctl","--no-pager","--no-ask-password",
                    "try-restart","--",service),timeout=60)
    if code!="OK":
        return "uncertain"  # PID 1 may continue a job after client timeout
    after=invocation(service)
    return "ready" if after is not None and after!=before else "uncertain"


def handle(conn):
    conn.settimeout(3)
    _,uid,_=struct.unpack("3i",conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
    if uid!=pwd.getpwnam("mcpdev").pw_uid:
        raise PermissionError("unauthorized peer")
    request=receive(conn)
    if not isinstance(request,dict) or set(request)!={"operation_id","service"}:
        raise ValueError("invalid restart request")
    operation_id,service=request["operation_id"],request["service"]
    if (not isinstance(operation_id,str) or not REQUEST.fullmatch(operation_id)
            or not isinstance(service,str) or not UNIT.fullmatch(service)):
        raise ValueError("invalid restart request")
    if service not in catalog():
        send(conn,{"state":"denied"})
        return
    # Single socket worker plus a durable unresolved-receipt fence.
    root=trusted_dir(ROOT)
    fd=os.open(root/"broker.lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&0o077:
            raise PermissionError("invalid broker lock")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        previous=status(operation_id)
        if previous["state"]!="not_found":
            send(conn,previous if previous["service"]==service else {"state":"conflict"})
            return
        records=list(receipts().glob("*.json"))
        if len(records)>=MAX_RECEIPTS:
            send(conn,{"state":"ledger_full"})
            return
        if any(status(p.stem)["state"] in {"running","uncertain"} for p in records):
            send(conn,{"state":"blocked"})
            return
        result=save(operation_id,service,"running")
        try:
            send(conn,result)
        except OSError:
            pass  # durable acceptance survives connection loss
        conn.close()
        save(operation_id,service,restart(service))
    finally:
        os.close(fd)


def submit(operation_id,service):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(3)
        conn.connect(SOCKET)
        send(conn,{"operation_id":operation_id,"service":service})
        return receive(conn)


def worker():
    if (os.geteuid()!=0 or os.environ.get("LISTEN_PID")!=str(os.getpid())
            or os.environ.get("LISTEN_FDS")!="1"):
        raise PermissionError("owner-installed socket activation required")
    catalog()
    receipts()
    with socket.socket(fileno=3) as listener:
        while True:
            conn,_=listener.accept()
            with conn:
                try:
                    handle(conn)
                except (OSError,ValueError,KeyError,TypeError) as exc:
                    print(f"Host restart refused: {type(exc).__name__}",flush=True)
                    try:
                        send(conn,{"state":"unavailable"})
                    except OSError:
                        pass


if __name__=="__main__":
    worker()
