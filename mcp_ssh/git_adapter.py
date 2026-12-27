"""Local Git operations through isolated backend; remote publishing fails closed."""
import hashlib
import re

MAX_DIFF_BYTES = 256 * 1024

class DiffUnavailable(RuntimeError):
    pass

class SyncRejected(RuntimeError):
    """Verified pre-worktree rejection from trusted sync."""

# A single isolated step: temporary index and object storage disappear after review.
_REVIEW = r"""
import hashlib, os, pathlib, shutil, subprocess, sys, tempfile
git = ["git", "--no-replace-objects", "--no-optional-locks", "-c", "core.hooksPath=/dev/null",
       "-c", "core.fsmonitor=false", "-c", "core.splitIndex=false", "-c", "commit.gpgsign=false"]
def run(*args, env=None):
    return subprocess.check_output(git + list(args), env=env)
index = pathlib.Path(os.fsdecode(run("rev-parse", "--git-path", "index").strip())).resolve()
objects = pathlib.Path(os.fsdecode(run("rev-parse", "--git-path", "objects").strip())).resolve()
base = sys.argv[1]
if run("ls-files", "-u"):
    raise ValueError("unmerged paths require resolution")
with tempfile.TemporaryDirectory(prefix="mcp-review-", dir="/tmp") as d:
    root = pathlib.Path(d)
    (root / "objects").mkdir()
    env = dict(os.environ, GIT_INDEX_FILE=str(root / "index"), GIT_OBJECT_DIRECTORY=str(root / "objects"),
               GIT_ALTERNATE_OBJECT_DIRECTORIES=str(objects))
    if sys.argv[2] == "worktree":
        if index.is_file():
            shutil.copyfile(index, root / "index")
        else:
            run("read-tree", "HEAD", env=env)
        run("add", "-A", "--", ".", env=env)
    else:
        env = None
    diff = run("diff", "--cached", "--no-ext-diff", "--no-textconv", "--binary", base, "--", env=env)
    if len(diff) > int(sys.argv[3]):
        raise ValueError("DIFF_TOO_LARGE")
    sys.stdout.buffer.write(hashlib.sha256(diff).hexdigest().encode() + b"\n" + diff)
"""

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
    def branch_exists(self,name):
        try:
            self.command("show-ref","--verify","--quiet","refs/heads/"+name)
        except RuntimeError:
            return False
        return True
    def switch(self,name):
        self.command("switch","--no-guess","--no-overwrite-ignore",name)
    def review_diff(self, base="HEAD", *, staged=False):
        result=self.backend.run(("python3","-I","-c",_REVIEW,base,"staged" if staged else "worktree",str(MAX_DIFF_BYTES)),".",120)
        if result.status!="ok" or result.exit_code!=0 or result.log_error:
            raise DiffUnavailable("DIFF_TOO_LARGE" if "DIFF_TOO_LARGE" in result.stderr else "DIFF_LOG_FAILED" if result.log_error else "DIFF_EXEC_FAILED")
        raw=result.stdout.encode()
        if result.truncated:
            # Recover the bounded full stdout from the existing scoped artifact store.
            stdout=next((item for item in result.artifacts if item.get("kind")=="stdout"),None)
            store=getattr(self.backend,"artifact_store",None)
            if not stdout or stdout.get("truncated") or not store or stdout["size_bytes"]>MAX_DIFF_BYTES+65:
                raise DiffUnavailable("DIFF_ARTIFACT_INCOMPLETE")
            chunks=[]
            offset=0
            while offset is not None:
                chunk,offset,truncated=store.read(self.backend.principal,self.backend.workspace_id,stdout["id"],offset)
                if truncated:
                    raise DiffUnavailable("DIFF_ARTIFACT_INCOMPLETE")
                chunks.append(chunk)
            raw=b"".join(chunks)
        digest,sep,diff=raw.partition(b"\n")
        if not sep or len(diff)>MAX_DIFF_BYTES or hashlib.sha256(diff).hexdigest().encode()!=digest:
            raise DiffUnavailable("DIFF_HASH_OR_REDACTION_FAILED")
        if b"\nGIT binary patch\n" in diff:
            raise DiffUnavailable("DIFF_BINARY_UNSUPPORTED")
        return diff.decode("utf-8")
    def ancestor(self,base,head):
        try:
            self.command("merge-base","--is-ancestor",base,head)
        except RuntimeError:
            return False
        return True
    def commit(self,message,*,base=None,reviewed=None):
        self.command("add","-A","--",".")
        if base is not None and self.review_diff(base,staged=True)!=reviewed:
            raise RuntimeError("Staged diff differs from review")
        self.command("-c","user.name=MCP SSH","-c","user.email=mcp-ssh@localhost","commit","-m",message)
    def remote_head(self):
        if self.remote_reader is None:
            raise RuntimeError("trusted remote reader unavailable")
        return self.remote_reader()
    def push(self,*,expected_remote,expected_head,expected_diff):
        if self.publisher is None:
            raise RuntimeError("trusted publisher unavailable")
        self.publisher(expected_remote=expected_remote,expected_head=expected_head,expected_diff=expected_diff)
