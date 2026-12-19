"""Fail-closed cgroup v2 guard for a dedicated, administrator-delegated subtree."""
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4
import time

@dataclass(frozen=True)
class Limits:
    memory_bytes: int = 512 * 1024 * 1024
    pids: int = 64
    cpu_percent: int = 50
    def __post_init__(self):
        if not (16*1024*1024 <= self.memory_bytes <= 512*1024*1024 and 1 <= self.pids <= 64 and 1 <= self.cpu_percent <= 50):
            raise ValueError("resource limits outside policy")

class ResourceUnavailable(RuntimeError):
    pass

class CgroupGuard:
    def __init__(self, delegated_root, limits=Limits()):
        self.root = Path(delegated_root).resolve(strict=True)
        self.limits = limits
        self.path = None
    def __enter__(self):
        if not {"cpu","memory","pids"} <= set((self.root/"cgroup.subtree_control").read_text().split()):
            raise ResourceUnavailable("required controllers not delegated")
        path = self.root / ("mcp-step-" + uuid4().hex)
        path.mkdir()
        self.path = path
        try:
            for name, value in {
                "memory.max": self.limits.memory_bytes,
                "memory.swap.max": 0,
                "pids.max": self.limits.pids,
                "cpu.max": f"{self.limits.cpu_percent*1000} 100000",
                "memory.oom.group": 1,
            }.items():
                (path/name).write_text(str(value))
                if (path/name).read_text().strip() != str(value):
                    raise ResourceUnavailable("resource limit not applied")
            if not (path/"cgroup.kill").is_file():
                raise ResourceUnavailable("cgroup.kill unavailable")
            return self
        except BaseException:
            self.__exit__(None,None,None)
            raise
    def launcher_args(self, argv):
        if self.path is None:
            raise ResourceUnavailable("guard not active")
        # Fixed trusted launcher attaches itself before exec; no shell.
        import sys
        return [sys.executable, "-I", str(Path(__file__).with_name("_cgroup_launch.py").resolve()), str(self.path/"cgroup.procs"), *argv]
    def __exit__(self, *exc):
        if self.path is None:
            return
        path = self.path
        (path/"cgroup.kill").write_text("1")
        deadline = time.monotonic()+5
        while "populated 1" in (path/"cgroup.events").read_text().splitlines():
            if time.monotonic() >= deadline:
                raise ResourceUnavailable("cgroup cleanup incomplete")
            time.sleep(.02)
        path.rmdir()
        self.path = None
