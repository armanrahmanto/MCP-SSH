"""Cross-process lock and conservative dedicated-filesystem capacity guard."""
import fcntl
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from .resources import ResourceUnavailable

@contextmanager
def execution_lock(directory):
    root = Path(directory).resolve(strict=True)
    if not root.is_dir() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ResourceUnavailable("private lock directory required")
    fd = os.open(root/"execution.lock", os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ResourceUnavailable("invalid lock file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise ResourceUnavailable("execution slot busy") from None
        yield
    finally:
        os.close(fd)

def check_volume(workspace, *, max_bytes=2*1024**3, reserve_bytes=64*1024**2):
    """Require a separate, administrator-provisioned bounded filesystem.
    Capacity check is not a project quota or proof of exclusive mount ownership.
    """
    root = Path(workspace).resolve(strict=True)
    if not root.is_dir() or root == Path("/") or not root.is_mount() or root.stat().st_dev == root.parent.stat().st_dev:
        raise ResourceUnavailable("dedicated workspace filesystem required")
    fs = os.statvfs(root)
    if fs.f_blocks*fs.f_frsize > max_bytes or fs.f_bavail*fs.f_frsize < reserve_bytes or fs.f_favail < 128:
        raise ResourceUnavailable("workspace disk capacity outside policy")
