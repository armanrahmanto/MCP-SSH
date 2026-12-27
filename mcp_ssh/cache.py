"""Administrator-provisioned, physically bounded per-workspace cache."""
import os
from pathlib import Path
from .disk_guard import check_volume
from .resources import ResourceUnavailable

def validate_caches(workspaces, protected=()):
    occupied = [Path(p).resolve(strict=True) for p in protected]
    occupied += [w.root.resolve(strict=True) for w in workspaces.values()]
    for workspace in workspaces.values():
        if workspace.cache is None:
            continue
        cache = Path(workspace.cache)
        if not cache.is_absolute() or cache.resolve(strict=True) != cache:
            raise ResourceUnavailable("canonical cache path required")
        if any(cache.is_relative_to(p) or p.is_relative_to(cache) for p in occupied):
            raise ResourceUnavailable("cache overlaps protected path")
        if cache.stat().st_uid != os.getuid() or cache.stat().st_mode & 0o077:
            raise ResourceUnavailable("private cache required")
        check_volume(cache)
        if any(cache.stat().st_dev == p.stat().st_dev for p in occupied):
            raise ResourceUnavailable("cache filesystem must be exclusive")
        occupied.append(cache)

def cache_arguments(cache):
    check_volume(cache)
    args = ["--bind", str(cache), "/cache"]
    for name, value in (
        ("CARGO_HOME", "/cache/cargo"),
        ("CARGO_TARGET_DIR", "/cache/target"),
        ("PIP_CACHE_DIR", "/cache/pip"),
        ("PYTHONPYCACHEPREFIX", "/cache/pycache"),
        ("npm_config_cache", "/cache/npm"),
    ):
        args += ["--setenv", name, value]
    return args
