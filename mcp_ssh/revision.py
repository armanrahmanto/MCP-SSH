"""Conservative bounded snapshot of workspace contents, including Git index and refs."""
import hashlib
import os
import stat
from pathlib import Path
from .resources import ResourceUnavailable

def snapshot(root, *, max_files=100000, max_bytes=2*1024**3):
    root = Path(root).resolve(strict=True)
    digest = hashlib.sha256()
    count = total = 0
    def add(value):
        digest.update(len(value).to_bytes(8,"big"))
        digest.update(value)
    def visit(directory):
        nonlocal count,total
        for entry in sorted(os.scandir(directory),key=lambda e:os.fsencode(e.name)):
            count += 1
            if count > max_files:
                raise ResourceUnavailable("snapshot entry limit")
            path = Path(entry.path)
            before = entry.stat(follow_symlinks=False)
            add(os.fsencode(path.relative_to(root)))
            add(str(before.st_mode).encode())
            if stat.S_ISLNK(before.st_mode):
                add(os.fsencode(os.readlink(path)))
            elif stat.S_ISDIR(before.st_mode):
                if before.st_dev != root.stat().st_dev:
                    raise ResourceUnavailable("nested mount")
                visit(path)
            elif stat.S_ISREG(before.st_mode):
                if before.st_nlink != 1:
                    raise ResourceUnavailable("hardlinked file")
                total += before.st_size
                if total > max_bytes:
                    raise ResourceUnavailable("snapshot byte limit")
                fd = os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                with os.fdopen(fd,"rb") as stream:
                    actual = os.fstat(stream.fileno())
                    if actual != before:
                        raise ResourceUnavailable("workspace changed during snapshot")
                    content = hashlib.sha256()
                    remaining = before.st_size
                    while remaining:
                        chunk = stream.read(min(65536,remaining))
                        if not chunk:
                            raise ResourceUnavailable("file shortened")
                        content.update(chunk)
                        remaining -= len(chunk)
                    if stream.read(1) or os.fstat(stream.fileno()).st_mtime_ns != before.st_mtime_ns or os.fstat(stream.fileno()).st_ctime_ns != before.st_ctime_ns:
                        raise ResourceUnavailable("file changed during snapshot")
                    add(content.digest())
            else:
                raise ResourceUnavailable("unsupported workspace entry")
    visit(root)
    return digest.hexdigest()
