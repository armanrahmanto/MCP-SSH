"""Bounded per-stream capture, redaction before preview or storage."""
from .artifacts import redact, ArtifactQuota
import sqlite3

class LogCapture:
    def __init__(self, store, principal, workspace, secrets=(), preview=4096):
        if store is not None and (not principal or not workspace):
            raise ValueError("artifact scope required")
        self.store, self.principal, self.workspace = store, principal, workspace
        self.secrets, self.preview = tuple(secrets), preview
        self.limit = store.max_log if store else 1024*1024
        self.buffers = [bytearray(), bytearray()]
        self.overflow = [False, False]

    def feed(self, stream, chunk):
        buf = self.buffers[stream]
        room = self.limit - len(buf)
        buf.extend(chunk[:room])
        self.overflow[stream] |= len(chunk) > room

    def finish(self, *, interrupted=False):
        previews, artifacts = [], []
        truncated = log_error = False
        for i, buf in enumerate(self.buffers):
            # Never emit an incomplete secret at a capture boundary.
            # Conservatively suppress the entire overflowing stream.
            suppressed = self.overflow[i] or (interrupted and bool(buf))
            body = ("[incomplete output; suppressed]" if suppressed
                    else redact(buf.decode("utf-8", "replace"), self.secrets))
            raw = body.encode("utf-8")
            previews.append(raw[:self.preview].decode("utf-8", "ignore"))
            truncated |= suppressed or len(raw) > self.preview
            if self.store is not None and buf:
                try:
                    item = self.store.save(self.principal, self.workspace, raw,
                                           truncated=suppressed)
                    item["kind"] = "stdout" if i == 0 else "stderr"
                    artifacts.append(item)
                    truncated |= item["truncated"]
                except (ArtifactQuota, sqlite3.Error, OSError):
                    log_error = True
        return (*previews, truncated, tuple(artifacts), log_error)
