"""Local Git operations through isolated backend; remote publishing fails closed."""
import hashlib
import json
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
import hashlib, json, os, pathlib, re, shutil, subprocess, sys, tempfile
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
            # Rebuild stat-free index from its staged tree. Copying an index
            # gives it a newer timestamp and can hide same-size racy edits.
            tree = run("write-tree", env=env).decode("ascii").strip()
            (root / "index").unlink()
            run("read-tree", tree, env=env)
        else:
            run("read-tree", "HEAD", env=env)
        run("add", "-A", "--", ".", env=env)
    else:
        if index.is_file():
            shutil.copyfile(index, root / "index")
        else:
            run("read-tree", "HEAD", env=env)
    limit = int(sys.argv[3])
    operation = sys.argv[4] if len(sys.argv) > 4 else "diff"
    if operation in ("tree", "manifest"):
        tree = run("write-tree", env=env).decode("ascii").strip()
        base_tree = run("rev-parse",base+"^{tree}",env=env).decode("ascii").strip()
        result = dict(tree=tree,base_tree=base_tree)
        if operation == "manifest":
            raw = run("diff","--cached","--raw","-z","--no-abbrev","-M",base,"--",env=env)
            if len(raw)>limit:
                sys.exit(20)
            parts=iter(raw.split(b"\x00")[:-1])
            entries=[]
            checked=set()
            remaining=16*1024*1024
            reason=None
            # Preserve fail-closed publication: scan complete affected old/new blobs
            # without returning source or assembling a diff. Conservative by design.
            pattern=sys.argv[5]
            for header in parts:
                old_mode,mode,old_oid,oid,status=header.decode("ascii").lstrip(":").split()
                path=next(parts).decode("utf-8")
                old_path=path if status.startswith("R") else None
                if old_path is not None:
                    path=next(parts).decode("utf-8")
                item=dict(path=path,status=status[0],old_mode=old_mode,mode=mode,old_oid=old_oid,oid=oid)
                if old_path is not None: item["old_path"]=old_path
                entries.append(item)
                # Publication transfers candidate content, never the base blob.
                # Diff export retains its independent redaction gate.
                if re.search(pattern,path) or (old_path and re.search(pattern,old_path)):
                    item["redaction_required"]=True
                    reason="MANIFEST_REDACTION_REQUIRED"
                for m,o in ((mode,oid),):
                    if m=="000000" or o in checked or reason: continue
                    checked.add(o)
                    if m not in ("100644","100755"):
                        reason="MANIFEST_SPECIAL_FILE_UNSUPPORTED"; break
                    size=int(run("cat-file","-s",o,env=env))
                    remaining-=size
                    if remaining<0:
                        reason="MANIFEST_SCAN_LIMIT"; break
                    body=run("cat-file","blob",o,env=env)
                    if b"\x00" in body:
                        reason="MANIFEST_BINARY_UNSUPPORTED"; break
                    try: text=body.decode("utf-8")
                    except UnicodeDecodeError:
                        reason="MANIFEST_BINARY_UNSUPPORTED"; break
                    match = re.search(pattern,text)
                    if match:
                        item["redaction_required"]=True
                        item["redaction_blob"]="base" if o==old_oid else "candidate"
                        item["redaction_line"]=text.count("\n",0,match.start())+1
                        reason="MANIFEST_REDACTION_REQUIRED"; break
            result.update(files=entries,publication_blocker=reason)
        encoded=json.dumps(result,ensure_ascii=False,separators=(",",":")).encode()
        if len(encoded)>limit: sys.exit(20)
        sys.stdout.buffer.write(hashlib.sha256(encoded).hexdigest().encode()+b"\n"+encoded)
        sys.exit(0)
    if operation == "bundle":
        raw = run("diff", "--cached", "--raw", "-z", "--no-abbrev", "-M", base, "--", env=env)
        if len(raw) > limit:
            sys.exit(20)
        parts = iter(raw.split(b"\x00")[:-1])
        files = []
        total = 0
        for header in parts:
            old_mode, mode, old_oid, oid, status = header.decode("ascii").lstrip(":").split()
            path = next(parts).decode("utf-8")
            old_path = path if status.startswith("R") else None
            if old_path is not None:
                path = next(parts).decode("utf-8")
            if status[0] not in "AMDRT" or any(m not in ("000000","100644","100755") for m in (old_mode,mode)):
                sys.exit(22)
            item = dict(path=path, status=status[0], mode=mode, old_mode=old_mode)
            if old_path is not None:
                item["old_path"] = old_path
            if mode != "000000":
                size = int(run("cat-file", "-s", oid, env=env))
                total += size
                if total > limit:
                    sys.exit(20)
                body = run("cat-file", "blob", oid, env=env)
                if b"\x00" in body:
                    sys.exit(22)
                item.update(content=body.decode("utf-8"), sha256=hashlib.sha256(body).hexdigest())
            files.append(item)
        encoded = json.dumps(files,ensure_ascii=False,separators=(",",":")).encode()
        if len(encoded)>limit:
            sys.exit(20)
        sys.stdout.buffer.write(hashlib.sha256(encoded).hexdigest().encode()+b"\n"+encoded)
        sys.exit(0)
    with subprocess.Popen(git + ["diff", "--cached", "--no-ext-diff", "--no-textconv",
                                 "--binary", base, "--", *(":(literal)"+p for p in sys.argv[5:])], env=env, stdout=subprocess.PIPE) as proc:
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

_STATUS = r"""
import json, subprocess
git = ["git","--no-replace-objects","--no-optional-locks","-c","core.hooksPath=/dev/null","-c","core.fsmonitor=false","-c","commit.gpgsign=false"]
def run(*args): return subprocess.check_output(git+list(args))
head=run("rev-parse","HEAD").decode("ascii").strip()
branch=run("rev-parse","--abbrev-ref","HEAD").decode("utf-8").strip()
records=run("status","--porcelain","-z","--no-renames","--untracked-files=all").split(b"\x00")[:-1]
paths=[]
for record in records[:50]:
    line=record.decode("utf-8","replace")
    if len(json.dumps(paths+[line],ensure_ascii=True).encode())>2000:
        break
    paths.append(line)
print(json.dumps(dict(head=head,branch=None if branch=="HEAD" else branch,
    dirty=bool(records),changed_count=len(records),changed_files=paths,more_files=len(records)>len(paths)),ensure_ascii=True))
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
    def status_summary(self):
        result=self.backend.run(("python3","-I","-c",_STATUS),".",120)
        try:
            if result.status!="ok" or result.exit_code!=0 or result.truncated or result.log_error:
                raise RuntimeError("Git status unavailable")
            data=json.loads(result.stdout)
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}",data["head"]):
                raise RuntimeError("invalid HEAD")
            data.update(sync_configured=self.synchronizer is not None,publish_configured=self.publisher is not None)
            return data
        finally:
            self._discard_capture(result)
    def status(self):
        data=self.status_summary()
        return {k:data[k] for k in ("head","branch","dirty","sync_configured","publish_configured")}
    def reconcile_identical(self, target):
        # Only the index/ref advance; the working tree is never rewritten.
        staged = self.tree_identity("HEAD",staged=True)
        if staged["tree"] != staged["base_tree"]:
            return False
        identity = self.tree_identity(target)
        if identity["tree"] != identity["base_tree"]:
            return False
        if not self.ancestor(self.head(), target):
            return False
        self.command("reset","--mixed","--no-refresh",target)
        return True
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
    def review_diff(self, base="HEAD", *, staged=False, paths=()):
        return self._review_capture(base, staged=staged, paths=paths)
    def tree_identity(self, base="HEAD", *, staged=False):
        data = json.loads(self._review_capture(base, staged=staged, operation="tree"))
        for key in ("tree","base_tree"):
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", data[key]):
                raise DiffUnavailable("TREE_IDENTITY_INVALID")
        return data
    def manifest(self, base="HEAD"):
        from .artifacts import REDACTION_PATTERN
        data=json.loads(self._review_capture(base,operation="manifest",paths=(REDACTION_PATTERN,)))
        for key in ("tree","base_tree"):
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", data[key]):
                raise DiffUnavailable("TREE_IDENTITY_INVALID")
        return data
    def publication_files(self, base):
        return json.loads(self._review_capture(base, operation="bundle"))
    def _review_capture(self, base, *, staged=False, operation="diff", paths=()):
        result=self.backend.run(("python3","-I","-c",_REVIEW,base,"staged" if staged else "worktree",str(MAX_DIFF_BYTES),operation,*paths),".",120)
        try:
            if result.status!="ok" or result.exit_code!=0 or result.log_error:
                code={20:"DIFF_TOO_LARGE",21:"DIFF_ENCODING_UNSUPPORTED",22:"BUNDLE_FILE_UNSUPPORTED"}.get(result.exit_code)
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
            if operation == "diff" and b"\nGIT binary patch\n" in diff:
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
    def commit(self,message,*,base=None,reviewed=None,expected_tree=None):
        self.command("add","-A","--",".")
        if expected_tree is not None and self.tree_identity(staged=True)["tree"]!=expected_tree:
            raise RuntimeError("Staged tree differs from review")
        if expected_tree is None and base is not None and self.review_diff(base,staged=True)!=reviewed:
            raise RuntimeError("Staged diff differs from review")
        self.command("-c","user.name=MCP SSH","-c","user.email=mcp-ssh@localhost","commit","-m",message)
    def remote_head(self):
        if self.remote_reader is None:
            raise RuntimeError("trusted remote reader unavailable")
        return self.remote_reader()
    def push(self,*,expected_remote,expected_head,expected_diff=None,expected_tree=None):
        if self.publisher is None:
            raise RuntimeError("trusted publisher unavailable")
        if expected_tree is not None:
            self.publisher(expected_remote=expected_remote,expected_head=expected_head,expected_tree=expected_tree)
        else:
            self.publisher(expected_remote=expected_remote,expected_head=expected_head,expected_diff=expected_diff)
