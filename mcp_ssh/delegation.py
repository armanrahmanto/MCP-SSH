"""Prepare a child cgroup within an explicitly delegated systemd service only."""
import os
from pathlib import Path

from .resources import ResourceUnavailable


def prepare_service_cgroup(expected):
    if os.getuid() == 0:
        raise PermissionError("non-root backend required")
    line = next(line for line in Path("/proc/self/cgroup").read_text().splitlines()
                if line.startswith("0::"))
    current = Path("/sys/fs/cgroup") / line[3:].lstrip("/")
    unit = current.parent
    target = unit / "mcp-ssh-steps"
    if current.name != "tunnel" or not unit.name.endswith(".service") or Path(expected) != target:
        raise ResourceUnavailable("expected dedicated service subgroup required")
    required = {"cpu", "memory", "pids"}
    if (unit/"cgroup.procs").read_text().strip() or not required <= set((unit/"cgroup.controllers").read_text().split()):
        raise ResourceUnavailable("service delegation unavailable")
    (unit/"cgroup.subtree_control").write_text("+cpu +memory +pids")
    target.mkdir(exist_ok=True)
    if (target/"cgroup.procs").read_text().strip() or not required <= set((target/"cgroup.controllers").read_text().split()):
        raise ResourceUnavailable("step subtree unavailable")
    if any(path.is_dir() for path in target.iterdir()):
        raise ResourceUnavailable("existing step cgroups; stop service and reconcile before restart")
    (target/"cgroup.subtree_control").write_text("+cpu +memory +pids")
    return target
