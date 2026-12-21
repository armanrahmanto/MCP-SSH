"""Owner-approved workspace onboarding over a narrowly scoped local socket."""
import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import struct
import subprocess
import tempfile

ROOT = Path("/var/lib/mcp-ssh-admin")
SOCKET = "/run/mcp-ssh-workspace-admin.sock"
MANAGER = "/usr/local/sbin/workspace"
ALIAS = re.compile(r"[a-z][a-z0-9-]{0,47}")
REQUEST = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
PROTECTED = {"state", "pilot", "mcp-ssh"}


def trusted_json(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 65536:
            raise PermissionError("owner-controlled file required")
        return json.load(stream)


def catalog():
    info = ROOT.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise PermissionError("owner-controlled directory required")
    entries = trusted_json(ROOT / "approved.json")
    if not isinstance(entries, dict) or len(entries) > 64:
        raise ValueError("invalid approval catalog")
    for alias, entry in entries.items():
        if (not ALIAS.fullmatch(alias) or alias in PROTECTED or not isinstance(entry, dict)
                or set(entry) != {"repo", "branch", "size"}
                or not isinstance(entry["repo"], str) or len(entry["repo"]) > 200 or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", entry["repo"])
                or not isinstance(entry["branch"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,127}", entry["branch"])
                or type(entry["size"]) is not int or not 256 <= entry["size"] <= 2048):
            raise ValueError("invalid approved workspace")
    return entries


def results():
    path = ROOT / "results"
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise PermissionError("owner-controlled results required")
    return path


def status(alias):
    if not ALIAS.fullmatch(alias):
        raise ValueError("invalid workspace alias")
    try:
        return trusted_json(results() / (alias + ".json"))
    except FileNotFoundError:
        return {"workspace_id": alias, "state": "not_requested"}


def save(alias, request_id, state):
    data = dict(workspace_id=alias, request_id=request_id, state=state)
    with tempfile.NamedTemporaryFile(mode="w", dir=results(), delete=False) as stream:
        temp = Path(stream.name)
        json.dump(data, stream)
        stream.flush()
        os.fsync(stream.fileno())
        os.fchmod(stream.fileno(), 0o644)
    os.replace(temp, results() / (alias + ".json"))
    return data


def receive(conn):
    # One bounded line; no caller-controlled command, filesystem path, or flags.
    with conn.makefile("rb") as stream:
        raw = stream.readline(1025)
    if len(raw) > 1024 or not raw.endswith(b"\n"):
        raise ValueError("invalid request")
    return json.loads(raw)


def send(conn, value):
    conn.sendall(json.dumps(value).encode() + b"\n")


def provision(alias, request_id):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(3)
        conn.connect(SOCKET)
        send(conn, {"workspace_id": alias, "request_id": request_id})
        return receive(conn)


def handle(conn):
    conn.settimeout(3)
    _, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid != pwd.getpwnam("mcpdev").pw_uid:
        raise PermissionError("unauthorized peer")
    request = receive(conn)
    if not isinstance(request, dict) or set(request) != {"workspace_id", "request_id"}:
        raise ValueError("invalid request")
    alias, request_id = request["workspace_id"], request["request_id"]
    if not isinstance(alias, str) or not isinstance(request_id, str) or not REQUEST.fullmatch(request_id):
        raise ValueError("invalid request")
    entries = catalog()
    approved = entries.get(alias)
    if approved is None:
        send(conn, {"workspace_id": alias, "state": "denied"})
        return
    previous = status(alias)
    if previous.get("request_id") == request_id or previous["state"] == "running":
        send(conn, previous)
        return
    if any(status(other)["state"] == "running" for other in entries if other != alias):
        send(conn, {"workspace_id": alias, "state": "failed"})
        return
    info = os.stat(MANAGER, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise PermissionError("trusted workspace manager required")
    result = save(alias, request_id, "running")
    # A disconnect after durable acceptance must not trigger duplicate work.
    try:
        send(conn, result)
    except OSError:
        pass
    conn.close()
    try:
        subprocess.run([MANAGER, "ensure", alias, approved["repo"], approved["branch"],
                        "--size", str(approved["size"])], check=True, cwd="/",
                       env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C.UTF-8"})
    except (OSError, subprocess.CalledProcessError):
        save(alias, request_id, "failed")
    else:
        save(alias, request_id, "ready")


def worker():
    if os.geteuid() != 0 or os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        raise PermissionError("owner-installed socket activation required")
    catalog()
    with socket.socket(fileno=3) as listener:
        while True:
            conn, _ = listener.accept()
            with conn:
                try:
                    handle(conn)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    # Fixed error only; operational details remain in owner journal.
                    print(f"Workspace administration rejected: {type(exc).__name__}", flush=True)
                    try:
                        send(conn, {"state": "failed"})
                    except OSError:
                        pass


class WorkspaceAdmin:
    def run(self, principal, tool, request):
        action, alias = request["action"], request["workspace_id"]
        result = dict(version="1.0", request_id=request["request_id"], status="failed",
                      revision=None, summary="WORKSPACE_ADMIN_UNAVAILABLE", diagnostics=[],
                      artifacts=[], truncated=False, next_action=None, data={}, cursor=None)
        try:
            entries = catalog()
            if action == "catalog":
                result.update(status="ok", summary="ok", data={"workspaces": entries})
            elif alias not in entries:
                result.update(status="denied", summary="WORKSPACE_NOT_APPROVED")
            else:
                if action == "provision":
                    try:
                        data = provision(alias, request["request_id"])
                    except OSError:
                        data = status(alias)
                        if data.get("request_id") != request["request_id"] and data["state"] != "running":
                            result.update(summary="WORKSPACE_ADMIN_BUSY_OR_UNAVAILABLE", next_action="workspace/provision_status")
                            return result
                else:
                    data = status(alias)
                state = data["state"]
                result.update(status={"running": "accepted", "ready": "ok", "not_requested": "ok",
                                      "denied": "denied", "failed": "failed"}[state],
                              summary="WORKSPACE_" + state.upper(), data=data,
                              next_action="workspace/provision_status" if state == "running" else None)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return result


if __name__ == "__main__":
    worker()
