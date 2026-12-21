"""Local Git operations through isolated backend; remote publishing fails closed."""
import re

class SyncRejected(RuntimeError):
    """Verified pre-worktree rejection from trusted sync."""

class GitAdapter:
    def __init__(self,backend,remote_reader=None,publisher=None):
        self.backend=backend
        self.remote_reader=remote_reader
        self.publisher=publisher
        self.synchronizer=None
        self.base_branch=None
    def command(self,*args):
        result=self.backend.run(("git","--no-replace-objects","--no-optional-locks","-c","core.hooksPath=/dev/null","-c","core.fsmonitor=false","-c","commit.gpgsign=false",*args),".",120)
        if result.status!="ok" or result.exit_code!=0 or result.truncated or result.log_error:
            raise RuntimeError("Git command failed or output incomplete")
        return result.stdout
    def head(self):
        head=self.command("rev-parse","HEAD").strip()
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}",head):
            raise RuntimeError("invalid HEAD")
        return head
    def status(self):
        branch=self.command("rev-parse","--abbrev-ref","HEAD").strip()
        return dict(head=self.head(),branch=None if branch=="HEAD" else branch,
                    dirty=bool(self.command("status","--porcelain","--untracked-files=normal").strip()),
                    sync_configured=self.synchronizer is not None,publish_configured=self.publisher is not None)
    def sync(self,expected_remote):
        if self.synchronizer is None:
            raise RuntimeError("trusted sync unavailable")
        return self.synchronizer(expected_remote=expected_remote,expected_head=self.head())
    def branch(self,name):
        self.command("switch","-c",name)
    def review_diff(self, base="HEAD"):
        # Reject untracked files until a complete review can include them.
        if self.command("ls-files","--others","--exclude-standard").strip():
            raise RuntimeError("untracked files require explicit review support")
        return self.command("diff","--no-ext-diff","--no-textconv","--binary",base,"--")
    def commit(self,message):
        self.command("add","-u","--")
        self.command("-c","user.name=MCP SSH","-c","user.email=mcp-ssh@localhost","commit","-m",message)
    def remote_head(self):
        if self.remote_reader is None:
            raise RuntimeError("trusted remote reader unavailable")
        return self.remote_reader()
    def push(self,*,expected_remote,expected_head,expected_diff):
        if self.publisher is None:
            raise RuntimeError("trusted publisher unavailable")
        self.publisher(expected_remote=expected_remote,expected_head=expected_head,expected_diff=expected_diff)
