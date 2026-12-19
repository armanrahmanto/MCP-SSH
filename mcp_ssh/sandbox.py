"""Linux bubblewrap backend; no unsandboxed fallback."""
import os
import selectors
import signal
import subprocess
import time
from pathlib import Path
from .batch import StepResult

class SandboxUnavailable(RuntimeError):
    pass

class BubblewrapBackend:
    def __init__(self, workspace, *, executable="/usr/bin/bwrap", output_limit=4096):
        self.root = Path(workspace).resolve(strict=True)
        self.executable = Path(executable)
        if not self.root.is_dir() or self.root == Path("/") or not self.executable.is_absolute() or not self.executable.is_file() or not os.access(self.executable, os.X_OK):
            raise SandboxUnavailable("sandbox unavailable")
        if not 1 <= output_limit <= 4096:
            raise ValueError("invalid output limit")
        self.output_limit = output_limit

    def command(self, argv, cwd):
        target = (self.root / cwd).resolve(strict=True)
        if not target.is_relative_to(self.root) or not target.is_dir():
            raise ValueError("cwd outside workspace")
        relative = target.relative_to(self.root)
        cmd = [str(self.executable), "--unshare-all", "--die-with-parent", "--new-session",
               "--clearenv", "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "HOME", "/tmp",
               "--ro-bind", "/usr", "/usr"]
        for path in ("/bin", "/lib", "/lib64"):
            if os.path.islink(path):
                cmd += ["--symlink", os.readlink(path), path]
            elif os.path.isdir(path):
                cmd += ["--ro-bind", path, path]
        return cmd + ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
                      "--bind", str(self.root), "/workspace", "--chdir", str(Path("/workspace") / relative),
                      "--", *argv]

    def run(self, argv, cwd, timeout_s):
        if not 0 < timeout_s <= 300:
            raise ValueError("invalid timeout")
        start = time.monotonic()
        cmd = self.command(argv, cwd)
        buffers = [bytearray(), bytearray()]
        truncated = False
        timed_out = False
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env={"PATH": "/usr/bin:/bin"}, start_new_session=True) as proc:
            try:
                with selectors.DefaultSelector() as sel:
                    for i, stream in enumerate((proc.stdout, proc.stderr)):
                        sel.register(stream, selectors.EVENT_READ, i)
                    while sel.get_map():
                        remaining = timeout_s - (time.monotonic() - start)
                        if remaining <= 0:
                            timed_out = True
                            break
                        for key, _ in sel.select(remaining):
                            chunk = os.read(key.fd, 8192)
                            if not chunk:
                                sel.unregister(key.fileobj)
                                continue
                            buf = buffers[key.data]
                            room = self.output_limit - len(buf)
                            buf.extend(chunk[:room])
                            truncated |= len(chunk) > room
                if not timed_out:
                    try:
                        proc.wait(timeout=max(0, timeout_s - (time.monotonic() - start)))
                    except subprocess.TimeoutExpired:
                        timed_out = True
            finally:
                if timed_out or proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
            code = proc.returncode
        return StepResult("timeout" if timed_out else "ok" if code == 0 else "failed",
                          None if timed_out else code, int((time.monotonic()-start)*1000),
                          *(buf.decode("utf-8", errors="replace") for buf in buffers), truncated)
