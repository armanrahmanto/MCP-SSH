import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from mcp_ssh.cache import validate_caches, cache_arguments, clean_cache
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

    def test_mount_and_clean_validation(self):
        with tempfile.TemporaryDirectory() as tmp, patch("mcp_ssh.cache.check_volume"):
            cache = Path(tmp)
            args = cache_arguments(cache)
            self.assertEqual(args[:3], ["--bind", str(cache / "work"), "/cache"])
            self.assertIn("/cache/target", args)
            marker = cache / "work" / "artifact"
            marker.write_text("untrusted")
            with clean_cache(cache) as scratch:
                clean = cache_arguments(cache, scratch)
                self.assertEqual(clean[:3], ["--bind", str(scratch), "/cache"])
                self.assertFalse((scratch / "artifact").exists())
            self.assertFalse(scratch.exists())
            self.assertTrue(marker.exists())

    def test_symlink_work_rejected(self):
        with tempfile.TemporaryDirectory() as tmp, patch("mcp_ssh.cache.check_volume"):
            cache = Path(tmp) / "cache"
            cache.mkdir(mode=0o700)
            (cache / "work").symlink_to(tmp, target_is_directory=True)
            with self.assertRaises(ResourceUnavailable):
                cache_arguments(cache)

    def test_vendor_mount_is_readonly(self):
        with tempfile.TemporaryDirectory() as tmp, patch("mcp_ssh.cache.check_volume"):
            cache = Path(tmp)
            (cache / "vendor").mkdir()
            # Simulate administrator ownership on unprivileged CI; mount flags only.
            with patch("mcp_ssh.cache.cache_child", side_effect=lambda c,p,owner: p):
                args = cache_arguments(cache)
            self.assertEqual(args[3:6], ["--ro-bind", str(cache / "vendor"), "/vendor"])
            self.assertNotIn(str(cache), args)
