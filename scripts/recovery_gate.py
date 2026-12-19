"""Actual abrupt-worker death and fail-closed restart probe, isolated unit only."""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from mcp_ssh.delegation import prepare_service_cgroup
from mcp_ssh.replay import ReplayLedger, ReplayConflict
from mcp_ssh.resources import CgroupGuard, ResourceUnavailable


def main():
    expected = Path("/sys/fs/cgroup/system.slice/mcp-ssh-v2-recovery.service/mcp-ssh-steps")
    target = prepare_service_cgroup(expected)
    with tempfile.TemporaryDirectory() as state:
        request = {"workspace_id":"fixture","request_id":"interrupted"}
        pid = os.fork()
        if pid == 0:
            # Leave an actual pending reservation and populated cgroup by exiting
            # without invoking normal ContextManager cleanup.
            ReplayLedger(state).reserve("test","execute",request)
            guard = CgroupGuard(target)
            guard.__enter__()
            subprocess.Popen(guard.launcher_args([sys.executable,"-B","-c","import time; time.sleep(20)"]),
                             stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            deadline = time.monotonic()+3
            while "populated 1" not in (guard.path/"cgroup.events").read_text().splitlines():
                if time.monotonic() >= deadline:
                    os._exit(2)
                time.sleep(.02)
            os._exit(0)
        _,status = os.waitpid(pid,0)
        paths = list(target.glob("mcp-step-*"))
        try:
            assert os.waitstatus_to_exitcode(status)==0 and len(paths)==1
            assert "populated 1" in (paths[0]/"cgroup.events").read_text().splitlines()
            try:
                prepare_service_cgroup(expected)
            except ResourceUnavailable as exc:
                assert "existing step cgroups" in str(exc),exc
            else:
                raise AssertionError("restart accepted stale cgroup")
            try:
                ReplayLedger(state).reserve("test","execute",request)
            except ReplayConflict as exc:
                assert "pending or interrupted" in str(exc),exc
            else:
                raise AssertionError("interrupted mutation accepted for replay")
            print("Abrupt worker death: stale cgroup and pending replay rejected: PASS",flush=True)
        finally:
            for path in paths:
                guard = CgroupGuard(target)
                guard.path = path
                guard.__exit__(None,None,None)
        assert not list(target.glob("mcp-step-*"))
        prepare_service_cgroup(expected)
        print("Operator cleanup and fresh delegation: PASS",flush=True)


if __name__ == "__main__":
    main()
