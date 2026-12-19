"""Targeted M9 evidence in the existing owner-run isolated runtime unit."""
import errno
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from mcp_ssh.disk_guard import execution_lock
from mcp_ssh.resources import CgroupGuard, Limits
from mcp_ssh.sandbox import BubblewrapBackend


def counters(path):
    return {key: int(value) for key, value in
            (line.split() for line in path.read_text().splitlines())}


def run(volume, delegated):
    with tempfile.TemporaryDirectory() as state:
        backend = BubblewrapBackend(volume, delegated_root=delegated, lock_directory=state)
        names = ("mnt", "pid", "net", "ipc", "uts", "user")
        probe = "import os,json; print(json.dumps({n:os.readlink('/proc/self/ns/'+n) for n in " + repr(names) + "}))"
        result = backend.run(("python3", "-c", probe), ".", 5)
        assert result.status == "ok", result
        actual = json.loads(result.stdout)
        assert all(actual[n] != os.readlink("/proc/self/ns/"+n) for n in names), actual
        print("Namespace identity: PASS", flush=True)
        with execution_lock(state):
            cmd = ("from mcp_ssh.disk_guard import execution_lock; "
                   "from mcp_ssh.resources import ResourceUnavailable\n"
                   "try:\n with execution_lock(" + repr(state) + "): pass\n"
                   "except ResourceUnavailable as e:\n assert str(e)=='execution slot busy'\n"
                   "else: raise AssertionError('second process acquired lock')")
            subprocess.run([sys.executable, "-B", "-c", cmd], check=True, timeout=5)
        print("Cross-process execution lock: PASS", flush=True)

    # Exercise real limits with trusted, short-lived probes, not unbounded stress tests.
    with CgroupGuard(delegated, Limits(memory_bytes=32*1024**2, pids=4, cpu_percent=10)) as guard:
        path = guard.path
        payload = """import os, time
end = time.monotonic() + .7
while time.monotonic() < end: pass
for i in range(5):
    try:
        pid = os.fork()
    except BlockingIOError:
        break
    if pid == 0:
        time.sleep(10)
        os._exit(0)
else:
    raise AssertionError('PID limit not enforced')
"""
        subprocess.run(guard.launcher_args([sys.executable, "-B", "-c", payload]),
                       check=True, timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assert counters(path/"cpu.stat")["nr_throttled"] > 0
        assert counters(path/"pids.events")["max"] > 0
        assert counters(path/"cgroup.events")["populated"] == 1
    assert not path.exists(), "descendant cleanup incomplete"
    print("CPU throttling, PID enforcement, descendant cleanup: PASS", flush=True)

    with CgroupGuard(delegated, Limits(memory_bytes=32*1024**2)) as guard:
        result = subprocess.run(guard.launcher_args([sys.executable, "-B", "-c", "x=bytearray(64*1024**2)"]),
                                timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assert result.returncode != 0 and counters(guard.path/"memory.events")["oom_kill"] > 0
    print("Memory limit enforcement: PASS", flush=True)

    # The dedicated 128 MiB tmpfs must reject an allocation larger than its capacity.
    with tempfile.TemporaryFile(dir=volume) as stream:
        fs = os.statvfs(volume)
        try:
            os.posix_fallocate(stream.fileno(), 0, (fs.f_blocks + 1)*fs.f_frsize)
        except OSError as exc:
            assert exc.errno == errno.ENOSPC, exc
        else:
            raise AssertionError("workspace allocation exceeded filesystem capacity")
    assert not list(delegated.glob("mcp-step-*"))
    print("Physical workspace bound: PASS", flush=True)
    print("Targeted M9 runtime evidence complete; other deployment gates remain open.", flush=True)
