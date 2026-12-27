"""Opt-in, passwordless access to one administrator-isolated development cluster."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
from urllib.parse import quote

HOST_ROOT = Path("/run/mcp-postgresql")
SANDBOX_DIR = "/run/mcp-postgres"
IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]{0,62}")
WORKSPACE = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")


class PostgresUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class PostgresAccess:
    workspace: str
    database: str
    role: str
    port: int = 5432

    def __post_init__(self):
        if (not isinstance(self.workspace, str) or not WORKSPACE.fullmatch(self.workspace)
                or any(not isinstance(name, str) or not IDENTIFIER.fullmatch(name)
                       for name in (self.database, self.role))
                or self.role == "postgres" or self.role.startswith("pg_")
                or self.database in {"postgres", "template0", "template1"}
                or type(self.port) is not int or not 1 <= self.port <= 65535):
            raise ValueError("invalid PostgreSQL configuration")

    @classmethod
    def from_config(cls, workspace, value):
        if not isinstance(value, dict) or not {"database", "role"} <= value.keys() or not value.keys() <= {"database", "role", "port"}:
            raise ValueError("invalid PostgreSQL configuration")
        return cls(workspace, **value)

    @property
    def socket(self):
        return HOST_ROOT / self.workspace / f".s.PGSQL.{self.port}"

    def check_endpoint(self):
        # Every ancestor above the dedicated PostgreSQL-owned directory is root
        # controlled. Never follow symlinks or expose a directory tree.
        endpoint = self.socket
        try:
            for parent in endpoint.parent.parents:
                info = parent.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                    raise PostgresUnavailable("untrusted PostgreSQL socket ancestor")
            directory = endpoint.parent.lstat()
            sock = endpoint.lstat()
            if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid in (0, os.getuid())
                    or directory.st_mode & 0o022 or not stat.S_ISSOCK(sock.st_mode)
                    or sock.st_uid != directory.st_uid or sock.st_nlink != 1):
                raise PostgresUnavailable("untrusted PostgreSQL endpoint")
        except OSError:
            raise PostgresUnavailable("PostgreSQL endpoint unavailable") from None
        return endpoint

    def arguments(self):
        endpoint = self.check_endpoint()
        url = f"postgresql://{self.role}@localhost:{self.port}/{self.database}?host={quote(SANDBOX_DIR, safe='')}"
        args = ["--dir", SANDBOX_DIR, "--ro-bind", str(endpoint), f"{SANDBOX_DIR}/{endpoint.name}"]
        for key, value in (("PGHOST", SANDBOX_DIR), ("PGPORT", str(self.port)),
                           ("PGDATABASE", self.database), ("PGUSER", self.role),
                           ("DATABASE_URL", url)):
            args += ["--setenv", key, value]
        return args


def validate_postgres(workspaces):
    if not any(w.postgres is not None for w in workspaces.values()):
        return
    for name, workspace in workspaces.items():
        if workspace.postgres is not None and workspace.postgres.workspace != name:
            raise ValueError("PostgreSQL workspace mismatch")
        for path in (workspace.root, workspace.cache):
            if path is not None:
                path = Path(path).resolve()
                if path.is_relative_to(HOST_ROOT) or HOST_ROOT.is_relative_to(path):
                    raise ValueError("workspace overlaps PostgreSQL sockets")
