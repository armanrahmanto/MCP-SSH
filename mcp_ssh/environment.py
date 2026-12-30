"""Owner-provisioned immutable Python environment, independent of source revision."""
from dataclasses import dataclass
import os
from pathlib import Path
import stat

from .cache import cache_child, check_cache
from .resources import ResourceUnavailable

OWNER_UID = 0
MOUNT = "/venv"


class EnvironmentUnavailable(ResourceUnavailable):
    pass


def _walk_error(error):
    raise error


@dataclass(frozen=True)
class EnvironmentProfile:
    revision: str

    @classmethod
    def from_config(cls, value):
        if (not isinstance(value, dict) or set(value) != {"revision", "python_venv"}
                or value["python_venv"] is not True or not isinstance(value["revision"], str)
                or not 1 <= len(value["revision"]) <= 128):
            raise ValueError("invalid environment profile")
        return cls(value["revision"])

    def path(self, cache):
        try:
            if cache is None:
                raise ResourceUnavailable("environment requires private cache")
            cache = check_cache(cache)
            return cache_child(cache, cache / "python-venv", owner=OWNER_UID)
        except (OSError, ResourceUnavailable, RuntimeError) as exc:
            raise EnvironmentUnavailable("environment unavailable") from exc

    def validate(self, cache):
        """Audit once at startup. Jobs only see the read-only mount."""
        root = self.path(cache)
        for directory, dirs, files in os.walk(root, followlinks=False, onerror=_walk_error):
            for name in dirs + files:
                path = Path(directory) / name
                info = path.lstat()
                if info.st_uid != OWNER_UID:
                    raise ResourceUnavailable("environment is not owner controlled")
                if stat.S_ISLNK(info.st_mode):
                    target = path.resolve(strict=True)
                    link = Path(os.readlink(path))
                    internal = not link.is_absolute() and target.is_relative_to(root)
                    interpreter = (path.parent == root / "bin" and path.name.startswith("python")
                                   and target.is_relative_to("/usr/bin") and target.name.startswith("python"))
                    if not internal and not interpreter:
                        raise ResourceUnavailable(f"environment symlink escapes runtime: {path.relative_to(root)}")
                elif not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)) or info.st_mode & 0o022:
                    raise ResourceUnavailable("invalid or writable environment member")
        cfg = root / "pyvenv.cfg"
        python = root / "bin/python"
        if not cfg.is_file():
            raise ResourceUnavailable("missing venv configuration")
        settings = {}
        for line in cfg.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep:
                key = key.strip().lower()
                if key in settings:
                    raise ResourceUnavailable("duplicate venv configuration")
                settings[key] = value.strip()
        if (not python.is_file() or not os.access(python, os.X_OK)
                or settings.get("include-system-site-packages", "").lower() != "false"
                or settings.get("home") != "/usr/bin"):
            raise ResourceUnavailable("isolated Python venv required")
        return root

    def command(self, cache, argv):
        root = self.path(cache)
        args = ["--ro-bind", str(root), MOUNT, "--setenv", "VIRTUAL_ENV", MOUNT,
                "--setenv", "PYTHONNOUSERSITE", "1"]
        # Explicit mapping; do not let a venv replace git, cargo or other allowed commands.
        if argv[0] in ("python", "python3", "pytest"):
            args += ["--setenv", "PATH", "/venv/bin:/usr/bin:/bin"]
            argv = [MOUNT + "/bin/python", *(["-m", "pytest"] if argv[0] == "pytest" else []), *argv[1:]]
        return args, argv
