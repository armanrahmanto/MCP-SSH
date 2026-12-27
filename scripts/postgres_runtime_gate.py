"""Owner-only runtime acceptance in a dedicated transient service and empty volume."""
import os
import sys
import tempfile
from pathlib import Path

from mcp_ssh.delegation import prepare_service_cgroup
from mcp_ssh.postgres import PostgresAccess
from mcp_ssh.revision import snapshot
from mcp_ssh.sandbox import BubblewrapBackend


def main():
    root = Path(sys.argv[1]).resolve(strict=True)
    port = int(sys.argv[2])
    line = next(x for x in Path("/proc/self/cgroup").read_text().splitlines() if x.startswith("0::"))
    current = Path("/sys/fs/cgroup") / line[3:].lstrip("/")
    if (root.parent != Path("/run") or not root.name.startswith("mcp-pg-gate.")
            or not root.is_mount() or any(root.iterdir())
            or not current.parent.name.startswith("mcp-ssh-pg-preflight-")):
        raise PermissionError("dedicated empty fixture and transient service required")
    delegated = prepare_service_cgroup(current.parent / "mcp-ssh-steps")
    before = snapshot(root)
    with tempfile.TemporaryDirectory() as state:
        def backend(postgres=None):
            return BubblewrapBackend(root, delegated_root=delegated,
                                     lock_directory=state, postgres=postgres)

        pg = backend(PostgresAccess("wanusada", "wanu_dev", "wanu_app", port))
        legacy = backend()
        def run(b, argv, expected="ok"):
            result = b.run(tuple(argv), ".", 10)
            if result.status != expected or (expected == "ok" and result.exit_code != 0):
                raise RuntimeError(f"{argv[0]}: {result.status}, code={result.exit_code}, {result.stderr[:400]}")
            return result

        run(pg, ["psql", "--version"])
        run(pg, ["pg_isready"])
        psql = ["psql", "-X", "-w", "-v", "ON_ERROR_STOP=1", "-Atq"]
        assert run(pg, psql + ["-c", "SELECT current_database() || ':' || current_user"]).stdout.strip() == "wanu_dev:wanu_app"
        assert run(pg, psql + ["-c", "BEGIN; CREATE TABLE public.mcp_pg_gate(n int); INSERT INTO public.mcp_pg_gate VALUES (7); SELECT n FROM public.mcp_pg_gate; ROLLBACK;"]).stdout.strip() == "7"
        assert run(pg, psql + ["-c", "SELECT to_regclass('public.mcp_pg_gate') IS NULL"]).stdout.strip() == "t"
        for argv in (psql + ["-U", "postgres", "-c", "SELECT 1"],
                     psql + ["-U", "mcppgwanusada", "-d", "postgres", "-c", "SELECT 1"],
                     psql + ["-d", "postgres", "-c", "SELECT 1"]):
            result = run(pg, argv, "failed")
            assert result.exit_code not in (0, None), "expected authentication failure"
            assert "pg_hba.conf" in result.stderr or "Peer authentication failed" in result.stderr, result.stderr
        denial = "import os,socket; assert not os.path.exists('/var/run/postgresql/.s.PGSQL.5432'); s=socket.socket(); s.settimeout(1); assert s.connect_ex(('127.0.0.1',5432)) != 0"
        run(pg, ["python3", "-B", "-c", denial])
        run(legacy, ["python3", "-B", "-c", denial + f"; assert not os.path.exists('/run/mcp-postgres/.s.PGSQL.{port}'); assert 'PGHOST' not in os.environ and 'DATABASE_URL' not in os.environ"])
        assert snapshot(root) == before
    assert not list(delegated.glob("mcp-step-*")), "step cgroup cleanup incomplete"
    print("PostgreSQL runtime gate PASS: correct role/database, rollback, denied elevated/other database, absent legacy socket, unchanged fixture.", flush=True)


if __name__ == "__main__":
    main()
