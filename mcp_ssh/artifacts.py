"""Scoped, bounded log storage. Never mount this database into a sandbox."""
import re
import sqlite3
from pathlib import Path
from uuid import uuid4

class ArtifactQuota(RuntimeError):
    pass

def redact(text, secrets=()):
    for secret in sorted(set(secrets), key=len, reverse=True):
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return re.sub(r"(?i)(authorization\s*:\s*(?:bearer|basic)\s+|(?:api[_-]?key|password|token|secret)\s*[:=]\s*)[^\s,;]+", r"\1[REDACTED]", text)

class ArtifactStore:
    def __init__(self, directory, *, quota=32*1024*1024, max_log=1024*1024):
        root = Path(directory).resolve(strict=True)
        if not root.is_dir() or root.stat().st_mode & 0o077:
            raise PermissionError("private artifact directory required")
        if not 0 < max_log <= quota <= 32*1024*1024:
            raise ValueError("invalid artifact quota")
        self.path = root/"logs.sqlite3"
        self.quota, self.max_log = quota, max_log
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS logs (id TEXT PRIMARY KEY, principal TEXT NOT NULL, workspace TEXT NOT NULL, body BLOB NOT NULL, truncated INTEGER NOT NULL)")
    def connect(self):
        return sqlite3.connect(self.path, timeout=5)
    def save(self, principal, workspace, raw, *, secrets=(), truncated=False):
        if not principal or not workspace or not isinstance(raw, bytes):
            raise ValueError("invalid artifact")
        # Redact before clipping so a complete secret cannot be split by the limit.
        truncated |= len(raw) > self.max_log
        body = redact(raw.decode("utf-8", "replace"), secrets).encode()
        if len(body) > self.max_log:
            body = body[:self.max_log].decode("utf-8", "ignore").encode("utf-8")
            truncated = True
        key = uuid4().hex
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            used = db.execute("SELECT COALESCE(SUM(length(body)),0) FROM logs").fetchone()[0]
            if used + len(body) > self.quota:
                # Reclaim only this caller's oldest logs; never evict another scope.
                for old_id, size in db.execute(
                    "SELECT id,length(body) FROM logs WHERE principal=? AND workspace=? ORDER BY rowid",
                    (principal, workspace)).fetchall():
                    db.execute("DELETE FROM logs WHERE id=?", (old_id,))
                    used -= size
                    if used + len(body) <= self.quota:
                        break
            if used + len(body) > self.quota:
                raise ArtifactQuota("artifact quota exceeded")
            db.execute("INSERT INTO logs VALUES (?,?,?,?,?)",(key,principal,workspace,body,int(truncated)))
        return {"id":key,"kind":"log","size_bytes":len(body),"truncated":truncated}
    def read(self, principal, workspace, key, offset=0, limit=4096):
        if not 0 <= offset or not 1 <= limit <= 4096:
            raise ValueError("invalid range")
        with self.connect() as db:
            row = db.execute("SELECT substr(body,?,?),length(body),truncated FROM logs WHERE id=? AND principal=? AND workspace=?",(offset+1,limit,key,principal,workspace)).fetchone()
        if row is None:
            raise PermissionError("artifact unavailable")
        chunk,total,truncated = row
        return chunk, (offset+len(chunk) if offset+len(chunk)<total else None), bool(truncated)
