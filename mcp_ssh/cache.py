"""Administrator-provisioned, physically bounded per-workspace cache."""
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from .disk_guard import check_volume
from .resources import ResourceUnavailable

def check_cache(cache):
    cache = Path(cache)
    if not cache.is_absolute() or cache.resolve(strict=True) != cache:
        raise ResourceUnavailable("canonical cache path required")
    if cache.stat().st_uid != os.getuid() or cache.stat().st_mode & 0o077:
        raise ResourceUnavailable("private cache required")
    check_volume(cache)
    # Bubblewrap recursively binds mount trees: never expose nested host mounts.
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        mount = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4]))
        if mount != cache and mount.is_relative_to(cache):
            raise ResourceUnavailable("nested cache mount")
    return cache

def cache_child(cache, path, *, owner):
    path = Path(path)
    if (path.parent != cache or path.resolve(strict=True) != path
            or not path.is_dir() or path.stat().st_dev != cache.stat().st_dev
            or path.stat().st_uid != owner or path.stat().st_mode & 0o022):
        raise ResourceUnavailable("invalid cache directory")
    return path

def validate_caches(workspaces, protected=()):
    occupied = [Path(p).resolve(strict=True) for p in protected]
    occupied += [w.root.resolve(strict=True) for w in workspaces.values()]
    for workspace in workspaces.values():
        if workspace.cache is None:
            continue
        cache = Path(workspace.cache)
        if any(cache.is_relative_to(p) or p.is_relative_to(cache) for p in occupied):
            raise ResourceUnavailable("cache overlaps protected path")
        cache = check_cache(cache)
        if any(cache.stat().st_dev == p.stat().st_dev for p in occupied):
            raise ResourceUnavailable("cache filesystem must be exclusive")
        occupied.append(cache)

@contextmanager
def clean_cache(cache):
    cache = check_cache(cache)
    with tempfile.TemporaryDirectory(prefix="validation-", dir=cache) as scratch:
        yield Path(scratch)

def cache_arguments(cache, scratch=None):
    cache = check_cache(cache)
    if scratch is None:
        scratch = cache / "work"
        scratch.mkdir(mode=0o700, exist_ok=True)
    writable = cache_child(cache, scratch, owner=os.getuid())
    args = ["--bind", str(writable), "/cache"]
    vendor = cache / "vendor"
    if vendor.exists() or vendor.is_symlink():
        vendor = cache_child(cache, vendor, owner=0)
        args += ["--ro-bind", str(vendor), "/vendor"]
    for name, value in (
        ("CARGO_HOME", "/cache/cargo"),
        ("CARGO_TARGET_DIR", "/cache/target"),
        ("PIP_CACHE_DIR", "/cache/pip"),
        ("PYTHONPYCACHEPREFIX", "/cache/pycache"),
        ("npm_config_cache", "/cache/npm"),
    ):
        args += ["--setenv", name, value]
    return args
