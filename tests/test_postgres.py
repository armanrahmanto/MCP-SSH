import unittest
import tempfile
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp_ssh.command_policy import CommandPolicy, PolicyDenied
from mcp_ssh.postgres import PostgresAccess, PostgresUnavailable, validate_postgres
from mcp_ssh.registry import Registry, Workspace
from mcp_ssh.sandbox import BubblewrapBackend


class PostgresTests(unittest.TestCase):
    def setUp(self):
        self.pg = PostgresAccess.from_config("wanusada", {"database": "wanu", "role": "wanu_app"})
        self.policy = CommandPolicy(frozenset({"postgresql"}), frozenset({"psql", "pg_isready"}))

    def test_policy(self):
        for executable in ("psql", "pg_isready"):
            self.assertEqual(self.policy.check([executable, "--version"])[0], executable)
            with self.assertRaises(PolicyDenied):
                CommandPolicy(frozenset(), frozenset({executable})).check([executable])
        with self.assertRaises(PolicyDenied):
            self.policy.check(["pg_ctl", "start"])

    def test_config_rejects_secrets_and_invalid_names(self):
        for extra in ({"password": "secret"}, {"socket": "/tmp/"}, {"role": "bad/name"},
                      {"port": True}, {"port": 65536}, {"database": "x?y"},
                      {"role": "postgres"}, {"role": "pg_read_all_data"}, {"database": "template1"}):
            with self.assertRaises(ValueError):
                PostgresAccess.from_config("a", {"database": "db", "role": "app", **extra})
        with self.assertRaises(ValueError):
            PostgresAccess("../a", "db", "app")

    def test_registry_and_mount_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a").mkdir()
            (root / "b").mkdir()
            entries = {"wanusada": Workspace(root / "a", frozenset({"p"}), self.policy, postgres=self.pg),
                       "other": Workspace(root / "b", frozenset({"p"}), self.policy)}
            registry = Registry(entries)
            self.assertEqual(registry.authorize("p", "wanusada").postgres, self.pg)
            self.assertIsNone(registry.authorize("p", "other").postgres)
            with patch.object(PostgresAccess, "check_endpoint", return_value=self.pg.socket):
                cmd = BubblewrapBackend(root / "a", executable="/bin/true", postgres=self.pg).command(("psql",), ".")
            self.assertIn("--unshare-all", cmd)
            self.assertNotIn("--share-net", cmd)
            self.assertIn(str(self.pg.socket), cmd)
            self.assertNotIn(str(self.pg.socket.parent), cmd)
            self.assertIn("postgresql://wanu_app@localhost:5432/wanu?host=%2Frun%2Fmcp-postgres", cmd)
            legacy = BubblewrapBackend(root / "b", executable="/bin/true").command(("python3",), ".")
            self.assertNotIn("PGHOST", legacy)
            self.assertNotIn("DATABASE_URL", legacy)
            with self.assertRaises(ValueError):
                validate_postgres({"other": entries["wanusada"]})
            with self.assertRaises(ValueError):
                validate_postgres({"wanusada": entries["wanusada"], "other": Workspace(Path("/run"), frozenset({"p"}), self.policy)})

    def test_endpoint_checks(self):
        def info(mode, uid, links=1):
            return SimpleNamespace(st_mode=mode, st_uid=uid, st_nlink=links)
        directory = info(stat.S_IFDIR | 0o755, 0)
        pgdir = info(stat.S_IFDIR | 0o750, 123)
        sock = info(stat.S_IFSOCK | 0o770, 123)
        endpoint = self.pg.socket
        def check(path):
            return records.get(path, directory)
        records = {endpoint: sock, endpoint.parent: pgdir}
        with patch("mcp_ssh.postgres.os.getuid", return_value=1000), patch.object(Path, "lstat", check):
            self.assertEqual(self.pg.check_endpoint(), endpoint)
            for path, bad in ((endpoint, info(stat.S_IFREG | 0o644, 123)),
                              (endpoint, info(stat.S_IFSOCK | 0o770, 123, 2)),
                              (endpoint.parent, info(stat.S_IFLNK | 0o777, 123)),
                              (endpoint.parent, info(stat.S_IFDIR | 0o770, 123)),
                              (endpoint.parent, info(stat.S_IFDIR | 0o750, 1000)),
                              (endpoint.parent.parent, info(stat.S_IFDIR | 0o755, 123))):
                original = records.get(path)
                records[path] = bad
                with self.assertRaises(PostgresUnavailable):
                    self.pg.check_endpoint()
                if original is None:
                    del records[path]
                else:
                    records[path] = original
        with patch.object(Path, "lstat", side_effect=FileNotFoundError):
            with self.assertRaises(PostgresUnavailable):
                self.pg.check_endpoint()
