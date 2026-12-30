"""Local Git operations through isolated backend; remote publishing fails closed."""
import hashlib
import re
import logging
import sqlite3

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
    limit = int(sys.argv[3])
    with subprocess.Popen(git + ["diff", "--cached", "--no-ext-diff", "--no-textconv",
                                 "--binary", base, "--"], env=env, stdout=subprocess.PIPE) as proc:
        diff = proc.stdout.read(limit + 1)
        if len(diff) > limit:
            proc.kill()
            sys.exit(20)
        if proc.wait() != 0:
            sys.exit(1)
    try:
        diff.decode("utf-8")
    except UnicodeDecodeError:
        sys.exit(21)
    sys.stdout.buffer.write(hashlib.sha256(diff).hexdigest().encode() + b"\n" + diff)
"""

class GitAdapter:
    def __init__(self,backend,remote_reader=None,publisher=None):
        self.backend=backend
        self.remote_reader=remote_reader
        self.publisher=publisher
        self.synchronizer=None
        self.fetcher=None
        self.base_branch=None
    def _discard_capture(self,result):
        # Internal Git results never expose their capture IDs to callers.
        discard=getattr(getattr(self.backend,"artifact_store",None),"discard",None)
        if discard and result.artifacts:
            try:
                discard(self.backend.principal,self.backend.workspace_id,
                        [item["id"] for item in result.artifacts])
            except (sqlite3.Error,OSError):
                logging.getLogger(__name__).warning("Internal Git capture cleanup failed")
    def command(self,*args):
        result=self.backend.run(("git","--no-replace-objects","--no-optional-locks","-c","core.hooksPath=/dev/null","-c","core.fsmonitor=false","-c","commit.gpgsign=false",*args),".",120)
        try:
            if result.status!="ok" or result.exit_code!=0 or result.truncated or result.log_error:
                raise RuntimeError("Git command failed or output incomplete")
            return result.stdout
        finally:
            self._discard_capture(result)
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
    def fetch(self, expected_remote):
        if self.fetcher is None:
            raise RuntimeError("trusted fetch unavailable")
        return self.fetcher(expected_remote=expected_remote)
    def commit_exists(self, oid):
        try:
            return self.command("cat-file", "-t", oid).strip() == "commit"
        except RuntimeError:
            return False
    def branch(self,name,base=None):
        if base is None:
            self.command("switch","-c",name)
        else:
            self.command("switch","--no-overwrite-ignore","-c",name,base)
    def merge_ff(self, oid):
        self.command("merge","--ff-only","--no-edit","--no-overwrite-ignore",oid)
    def tag(self, name, oid):
        self.command("tag", "--no-sign", name, oid)
    def refs(self, kind, limit, prefix=""):
        namespace = "refs/heads/" if kind == "branches" else "refs/tags/"
        pattern = namespace + prefix + "*" if prefix else namespace
        raw = self.command("for-each-ref", "--sort=refname", f"--count={limit+1}",
                           "--format=%(refname)%09%(objectname)", pattern)
        entries = []
        for line in raw.splitlines():
            ref, sep, oid = line.partition("\t")
            if not sep or not ref.startswith(namespace) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid):
                raise RuntimeError("invalid ref output")
            entries.append({"name":ref[len(namespace):], "oid":oid})
        return entries[:limit], len(entries)>limit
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
        try:
            if result.status!="ok" or result.exit_code!=0 or result.log_error:
                code={20:"DIFF_TOO_LARGE",21:"DIFF_ENCODING_UNSUPPORTED"}.get(result.exit_code)
                raise DiffUnavailable(code or ("DIFF_LOG_FAILED" if result.log_error else "DIFF_EXEC_FAILED"))
            raw=result.stdout.encode()
            if result.truncated:
                stdout=next((item for item in result.artifacts if item.get("kind")=="stdout"),None)
                store=getattr(self.backend,"artifact_store",None)
                if not stdout or stdout.get("truncated") or not store or not 65<=stdout["size_bytes"]<=MAX_DIFF_BYTES+65:
                    raise DiffUnavailable("DIFF_ARTIFACT_INCOMPLETE")
                size=stdout["size_bytes"]
                chunks=[]
                offset=0
                while offset is not None:
                    try:
                        chunk,next_offset,truncated=store.read(self.backend.principal,self.backend.workspace_id,stdout["id"],offset)
                    except Exception as exc:
                        raise DiffUnavailable("DIFF_ARTIFACT_READ_FAILED") from exc
                    end=offset+len(chunk)
                    if truncated or not chunk or end>size or next_offset!=(end if end<size else None):
                        raise DiffUnavailable("DIFF_ARTIFACT_INCOMPLETE")
                    chunks.append(chunk)
                    offset=next_offset
                raw=b"".join(chunks)
            digest,sep,diff=raw.partition(b"\n")
            if not sep or len(diff)>MAX_DIFF_BYTES or hashlib.sha256(diff).hexdigest().encode()!=digest:
                raise DiffUnavailable("DIFF_HASH_OR_REDACTION_FAILED")
            if b"\nGIT binary patch\n" in diff:
                raise DiffUnavailable("DIFF_BINARY_UNSUPPORTED")
            try:
                return diff.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise DiffUnavailable("DIFF_ENCODING_UNSUPPORTED") from exc
        finally:
            self._discard_capture(result)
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
