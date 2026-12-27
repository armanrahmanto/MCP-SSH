import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from mcp_ssh.cache import validate_caches, cache_arguments
from mcp_ssh.revision import snapshot
from mcp_ssh.resources import ResourceUnavailable

class CacheTests(unittest.TestCase):
    def test_source_snapshot_remains_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "source"
            root.mkdir()
            cache = Path(tmp) / "cache"
            cache.mkdir()
            (root / "code").write_text("source")
            before = snapshot(root)
            (cache / "build").write_text("artifact")
            (cache / "alias").hardlink_to(cache / "build")
            self.assertEqual(before, snapshot(root))
            (root / "alias").hardlink_to(root / "code")
            with self.assertRaises(ResourceUnavailable):
                snapshot(root)

    def test_overlap_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ResourceUnavailable):
                validate_caches({"a": SimpleNamespace(root=root, cache=root)})

    def test_mount_and_environment(self):
        with patch("mcp_ssh.cache.check_volume") as guard:
            args = cache_arguments(Path("/private/cache"))
            guard.assert_called_once()
            self.assertEqual(args[:3], ["--bind", "/private/cache", "/cache"])
            self.assertIn("/cache/target", args)
