"""Linux bubblewrap backend; no unsandboxed fallback."""
import os
from contextlib import contextmanager
import selectors
import signal
import subprocess
import time
from pathlib import Path
from .batch import StepResult, CANCEL_EVENT
from .capture import LogCapture
from .disk_guard import execution_lock, check_volume
from .resources import CgroupGuard, ResourceUnavailable
from .postgres import PostgresUnavailable
from .environment import EnvironmentUnavailable
from .runtime_network import WRAPPER, RuntimeNetworkUnavailable
from threading import BoundedSemaphore

_SLOTS = BoundedSemaphore(1)

class SandboxUnavailable(RuntimeError):
    pass

class BubblewrapBackend:
    def __init__(self, workspace, *, executable="/usr/bin/bwrap", output_limit=4096, delegated_root=None, artifact_store=None, principal=None, workspace_id=None, secrets=(), lock_directory=None, cache=None, postgres=None, environment=None, runtime_network=None):
        self.root = Path(workspace).resolve(strict=True)
        self.executable = Path(executable)
        if not self.root.is_dir() or self.root == Path("/") or not self.executable.is_absolute() or not self.executable.is_file() or not os.access(self.executable, os.X_OK):
            raise SandboxUnavailable("sandbox unavailable")
        if not 1 <= output_limit <= 4096:
            raise ValueError("invalid output limit")
        self.output_limit = output_limit
        self.delegated_root = delegated_root
        self.artifact_store = artifact_store
        self.principal = principal
        self.workspace_id = workspace_id
        self.secrets = tuple(secrets)
        self.lock_directory = lock_directory
        self.cache = cache
        self.postgres = postgres
        self.environment = environment
        self.runtime_network = runtime_network
        self.validation_scratch = None

    @contextmanager
    def clean_validation(self):
        if self.cache is None:
            yield
            return
        from .cache import clean_cache
        with clean_cache(self.cache) as scratch:
            self.validation_scratch = scratch
            try:
                yield
            finally:
                self.validation_scratch = None

    def command(self, argv, cwd, proxy_socket=None):
        target = (self.root / cwd).resolve(strict=True)
        if not target.is_relative_to(self.root) or not target.is_dir():
            raise ValueError("cwd outside workspace")
        relative = target.relative_to(self.root)
        cmd = [str(self.executable), "--unshare-all", "--die-with-parent", "--new-session",
               "--clearenv", "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "HOME", "/tmp",
               "--setenv", "GIT_OPTIONAL_LOCKS", "0",
               "--ro-bind", "/usr", "/usr"]
        for path in ("/bin", "/lib", "/lib64"):
            if os.path.islink(path):
                cmd += ["--symlink", os.readlink(path), path]
            elif os.path.isdir(path):
                cmd += ["--ro-bind", path, path]
        if self.cache is not None:
            from .cache import cache_arguments
            cmd += cache_arguments(self.cache, self.validation_scratch)
        if self.environment is not None:
            env_args, argv = self.environment.command(self.cache, argv)
            cmd += env_args
        if self.postgres is not None:
            cmd += self.postgres.arguments()
        if proxy_socket is not None:
            cmd += self.runtime_network.arguments(proxy_socket)
            argv = ("/usr/bin/python3", "-I", WRAPPER, "bridge", *argv)
        return cmd + ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
                      "--bind", str(self.root), "/workspace", "--chdir", str(Path("/workspace") / relative),
                      "--", *argv]

    def run(self, argv, cwd, timeout_s):
        if not 0 < timeout_s <= 300:
            raise ValueError("invalid timeout")
        if self.delegated_root is None:
            raise ResourceUnavailable("delegated cgroup required")
        if self.lock_directory is None:
            raise ResourceUnavailable("shared lock directory required")
        if not _SLOTS.acquire(blocking=False):
            raise ResourceUnavailable("execution slot busy")
        try:
            with execution_lock(self.lock_directory):
                check_volume(self.root)
                if self.cache is not None:
                    check_volume(self.cache)
                with CgroupGuard(self.delegated_root) as guard:
                    try:
                        if self.runtime_network is not None and self.runtime_network.applies(argv):
                            with self.runtime_network.proxy(self.lock_directory, guard.launcher_args) as proxy_socket:
                                command = self.command(argv, cwd, proxy_socket)
                                return self._capture(guard.launcher_args(command), timeout_s)
                        command = self.command(argv, cwd)
                    except RuntimeNetworkUnavailable:
                        return StepResult("failed", 1, 0, stderr="Runtime network unavailable")
                    except PostgresUnavailable:
                        return StepResult("failed", 1, 0, stderr="PostgreSQL endpoint unavailable")
                    except EnvironmentUnavailable:
                        return StepResult("failed", 1, 0, stderr="Python environment unavailable")
                    return self._capture(guard.launcher_args(command), timeout_s)
        finally:
            _SLOTS.release()

    def _capture(self, cmd, timeout_s):
        start = time.monotonic()
        capture = LogCapture(self.artifact_store, self.principal, self.workspace_id, self.secrets, self.output_limit)
        timed_out = cancelled = False
        event = CANCEL_EVENT.get()
        if event is not None and event.is_set():
            return StepResult("cancelled", None, 0)
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env={"PATH": "/usr/bin:/bin"}, start_new_session=True) as proc:
            try:
                with selectors.DefaultSelector() as sel:
                    for i, stream in enumerate((proc.stdout, proc.stderr)):
                        sel.register(stream, selectors.EVENT_READ, i)
                    while sel.get_map():
                        if event is not None and event.is_set():
                            cancelled = True
                            break
                        remaining = timeout_s - (time.monotonic() - start)
                        if remaining <= 0:
                            timed_out = True
                            break
                        for key, _ in sel.select(min(remaining, .1) if event is not None else remaining):
                            chunk = os.read(key.fd, 8192)
                            if not chunk:
                                sel.unregister(key.fileobj)
                                continue
                            capture.feed(key.data, chunk)
                while not timed_out and not cancelled and proc.poll() is None:
                    if event is not None and event.is_set():
                        cancelled = True
                        break
                    remaining = timeout_s - (time.monotonic() - start)
                    if remaining <= 0:
                        timed_out = True
                        break
                    try:
                        proc.wait(timeout=min(remaining, .1) if event is not None else remaining)
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if cancelled or timed_out or proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
            code = proc.returncode
        stdout, stderr, truncated, artifacts, log_error = capture.finish(interrupted=timed_out or cancelled or code < 0)
        return StepResult("cancelled" if cancelled else "timeout" if timed_out else "ok" if code == 0 else "failed",
                          None if cancelled or timed_out else code, int((time.monotonic()-start)*1000),
                          stdout, stderr, truncated, artifacts, log_error)
