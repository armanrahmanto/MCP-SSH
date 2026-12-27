import hashlib
import unittest
from types import SimpleNamespace
from mcp_ssh.git_adapter import GitAdapter, DiffUnavailable, MAX_DIFF_BYTES

class ReviewCapacityTests(unittest.TestCase):
    def adapter(self, diff, corrupt=False):
        raw = hashlib.sha256(diff).hexdigest().encode() + b"\n" + diff
        if corrupt:
            raw += b"x"
        class Store:
            def read(self, principal, workspace, key, offset):
                chunk = raw[offset:offset+4096]
                end = offset + len(chunk)
                return chunk, end if end < len(raw) else None, False
        result = SimpleNamespace(status="ok", exit_code=0, log_error=False,
            stdout=raw[:4096].decode("utf-8", "ignore"), stderr="",
            truncated=len(raw)>4096,
            artifacts=[dict(kind="stdout", id="test", size_bytes=len(raw), truncated=False)])
        return GitAdapter(SimpleNamespace(run=lambda *args: result,
            artifact_store=Store(), principal="p", workspace_id="w"))

    def test_sizes(self):
        for size in (0, 12000, 16384, 65536, MAX_DIFF_BYTES):
            with self.subTest(size=size):
                self.assertEqual(self.adapter(b"a"*size).review_diff(), "a"*size)

    def test_unicode(self):
        diff = ("é漢"*10000).encode()
        self.assertEqual(self.adapter(diff).review_diff(), diff.decode())

    def test_oversize(self):
        with self.assertRaises(DiffUnavailable):
            self.adapter(b"a"*(MAX_DIFF_BYTES+1)).review_diff()

    def test_corruption(self):
        with self.assertRaisesRegex(DiffUnavailable, "DIFF_HASH_OR_REDACTION_FAILED"):
            self.adapter(b"a"*16000, corrupt=True).review_diff()

    def test_artifact_read_failure(self):
        adapter=self.adapter(b"a"*16000)
        def missing(*args):
            raise PermissionError("unavailable")
        adapter.backend.artifact_store.read=missing
        with self.assertRaisesRegex(DiffUnavailable,"DIFF_ARTIFACT_READ_FAILED"):
            adapter.review_diff()

    def test_invalid_pagination(self):
        adapter=self.adapter(b"a"*16000)
        adapter.backend.artifact_store.read=lambda *args: (b"a",0,False)
        with self.assertRaisesRegex(DiffUnavailable,"DIFF_ARTIFACT_INCOMPLETE"):
            adapter.review_diff()

    def test_invalid_utf8(self):
        with self.assertRaisesRegex(DiffUnavailable,"DIFF_ENCODING_UNSUPPORTED"):
            self.adapter(b"a"*16000+b"\xff").review_diff()
