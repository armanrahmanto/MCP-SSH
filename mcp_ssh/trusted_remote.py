"""Scoped HTTPS Git publication from a disposable trusted bare repository."""
import os
import re
import signal
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .git_adapter import GitAdapter

OID = re.compile(r"[0-9a-f]{40}")
MAX_BUNDLE = 64 * 1024 * 1024


@dataclass(frozen=True)
class RemoteTarget:
    url: str
    branch: str
    credential_helper: str | None = None

    def __post_init__(self):
        if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?/[A-Za-z0-9_./-]+", self.url):
            raise ValueError("HTTPS repository URL required")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_/-]{0,127}", self.branch) or "//" in self.branch or self.branch.endswith("/"):
            raise ValueError("invalid remote branch")
        if self.credential_helper is not None:
            helper = Path(self.credential_helper)
            if not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(helper)) or not helper.is_file() or not os.access(helper, os.X_OK):
                raise ValueError("trusted executable credential helper required")

    @property
    def ref(self):
        return "refs/heads/" + self.branch


class TrustedRemote:
    def __init__(self, target, adapter, workspace, state_directory):
        self.target, self.adapter = target, adapter
        self.workspace = Path(workspace).resolve(strict=True)
        self.state = Path(state_directory).resolve(strict=True)
        if not self.state.is_dir() or self.state.stat().st_uid != os.getuid() or self.state.stat().st_mode & 0o077:
            raise PermissionError("private publisher directory required")
        if self.state.is_relative_to(self.workspace) or self.workspace.is_relative_to(self.state):
            raise PermissionError("publisher state overlaps workspace")

    def _git(self, root, *args, hooks="/dev/null"):
        env = {"PATH": "/usr/bin:/bin", "HOME": str(root),
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
               "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https:file",
               "GIT_TEMPLATE_DIR": "", "LC_ALL": "C"}
        cmd = ["/usr/bin/git", "-c", f"core.hooksPath={hooks}", "-c", "credential.helper=",
               "-c", "credential.useHttpPath=true", "-c", "http.followRedirects=false",
               "-c", "push.followTags=false", "-c", "push.recurseSubmodules=no",
               "-c", "push.gpgSign=false", "-c", "fetch.fsckObjects=true"]
        if self.target.credential_helper:
            cmd += ["-c", "credential.helper=" + self.target.credential_helper]
        try:
            with subprocess.Popen(cmd + list(args), cwd=root, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  start_new_session=True) as proc:
                try:
                    stdout, _ = proc.communicate(timeout=120)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                    raise RuntimeError("trusted Git timed out") from None
                if proc.returncode or len(stdout) > 4096:
                    raise RuntimeError("trusted Git command failed or output too large")
        except OSError:
            raise RuntimeError("trusted Git command failed") from None
        return stdout.decode("utf-8").rstrip("\n")

    def _remote_head(self, root):
        result = self._git(root, "ls-remote", "--exit-code", "--refs", self.target.url, self.target.ref)
        fields = result.split()
        if len(fields) != 2 or fields[1] != self.target.ref or not OID.fullmatch(fields[0]):
            raise RuntimeError("remote branch unavailable")
        return fields[0]

    def remote_head(self):
        with tempfile.TemporaryDirectory(dir=self.state) as directory:
            root = Path(directory)
            self._git(root, "init", "--bare", "--template=")
            return self._remote_head(root)

    def _export(self, root):
        name = ".mcp-publish-" + uuid4().hex + ".bundle"
        source = self.workspace / name
        dest = root / "source.bundle"
        try:
            # Only the network-disabled workspace backend opens repository config.
            self.adapter.command("bundle", "create", name, "HEAD")
            fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= MAX_BUNDLE:
                    raise RuntimeError("invalid bundle")
                with dest.open("xb") as out:
                    remaining = info.st_size
                    while remaining:
                        chunk = stream.read(min(65536, remaining))
                        if not chunk:
                            raise RuntimeError("bundle shortened")
                        out.write(chunk)
                        remaining -= len(chunk)
                    after = os.fstat(stream.fileno())
                    if stream.read(1) or (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (info.st_size, info.st_mtime_ns, info.st_ctime_ns):
                        raise RuntimeError("bundle changed")
        finally:
            source.unlink(missing_ok=True)
        return dest

    def push(self, *, expected_remote, expected_head, expected_diff):
        if not OID.fullmatch(expected_remote) or not OID.fullmatch(expected_head):
            raise ValueError("full SHA-1 required")
        with tempfile.TemporaryDirectory(dir=self.state) as directory:
            root = Path(directory)
            self._git(root, "init", "--bare", "--template=")
            if self._remote_head(root) != expected_remote or self.adapter.head() != expected_head:
                raise RuntimeError("stale Git head")
            if expected_remote == expected_head:
                return
            bundle = self._export(root)
            self._git(root, "fetch", "--no-tags", "--no-recurse-submodules", str(bundle), "HEAD:refs/heads/publish")
            if self._git(root, "rev-parse", "refs/heads/publish") != expected_head:
                raise RuntimeError("bundle head mismatch")
            # Only one reviewed commit, with no hidden intermediate history.
            if self._git(root, "rev-list", "--parents", "-n", "1", expected_head) != f"{expected_head} {expected_remote}":
                raise RuntimeError("publication requires one fast-forward commit")
            actual = self._git(root, "diff", "--no-ext-diff", "--no-textconv", "--binary",
                               expected_remote, expected_head, "--")
            if actual != expected_diff.rstrip("\n"):
                raise RuntimeError("reviewed diff does not match exported commit")
            hooks = root / "trusted-hooks"
            hooks.mkdir(mode=0o700)
            hook = hooks / "pre-push"
            # Check the advertised old ID; receive-pack enforces it atomically.
            # No force flag or force-with-lease.
            hook.write_text("#!/bin/sh\nIFS=' ' read -r local oid remote old || exit 1\n"
                            f'[ "$local" = refs/heads/publish ] && [ "$oid" = {expected_head} ] && '
                            f'[ "$remote" = {self.target.ref} ] && [ "$old" = {expected_remote} ] || exit 1\n'
                            "if read -r extra; then exit 1; fi\nexit 0\n")
            hook.chmod(0o700)
            self._git(root, "push", "--porcelain", self.target.url,
                      "refs/heads/publish:" + self.target.ref, hooks=hooks)
            if self._remote_head(root) != expected_head:
                raise RuntimeError("push not verified")


def remote_adapter_factory(backend_factory, targets, state_directory):
    targets = dict(targets)

    def factory(principal, workspace_id, workspace):
        adapter = GitAdapter(backend_factory(principal, workspace_id, workspace))
        if workspace_id in targets:
            remote = TrustedRemote(targets[workspace_id], adapter, workspace.root, state_directory)
            adapter.remote_reader = remote.remote_head
            adapter.publisher = remote.push
        return adapter

    return factory
