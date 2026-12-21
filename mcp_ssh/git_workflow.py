"""Git orchestration; requires trusted isolated Git adapter and validation evidence."""
import hashlib
import json
import re
from .revision import snapshot
from .contracts import ContractError
from .artifacts import redact
from .git_adapter import GitAdapter, SyncRejected

class GitWorkflow:
    def __init__(self,adapter,validated):
        self.adapter=adapter
        self.validated=validated
    def review_id(self,principal,workspace,revision,head,remote,diff):
        return hashlib.sha256(json.dumps([principal,workspace,revision,head,remote,diff],ensure_ascii=False).encode()).hexdigest()
    def run(self,principal,workspace,root,req):
        action,payload=req["action"],req["payload"]
        revision=snapshot(root)
        def response(status,code,**data):
            return dict(status=status,summary=code,data=data)
        if action not in ("review","status") and revision!=req["expected_revision"]:
            return response("conflict","STALE_REVISION")
        git=self.adapter
        if action=="status":
            data=git.status()
            if snapshot(root)!=revision:
                return response("conflict","STALE_REVISION")
            return response("ok","ok",**data)
        head=git.head()
        if action=="sync":
            data=git.status()
            if not data["sync_configured"]:
                return response("failed","REMOTE_NOT_CONFIGURED")
            if data["dirty"]:
                return response("conflict","DIRTY_WORKTREE")
            if data["branch"]!=git.base_branch:
                return response("conflict","BASE_BRANCH_REQUIRED")
            try:
                git.sync(payload["expected_remote_head"])
            except SyncRejected as exc:
                return response("conflict",str(exc))
            if git.head()!=payload["expected_remote_head"]:
                raise RuntimeError("sync not verified")
            return response("ok","ok",head=git.head(),remote_head=payload["expected_remote_head"])
        if action=="branch":
            name=payload["name"]
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_/-]{0,127}",name) or "//" in name or name.endswith("/"):
                raise ContractError("invalid branch")
            git.branch(name)
            return response("ok","ok",head=git.head())
        if isinstance(git,GitAdapter) and git.remote_reader is None:
            return response("failed","REMOTE_NOT_CONFIGURED")
        if action in ("push","publish") and isinstance(git,GitAdapter) and git.publisher is None:
            return response("denied","PUBLICATION_NOT_AUTHORIZED")
        remote=git.remote_head()
        diff=git.review_diff(remote)
        if not isinstance(diff,str) or len(diff.encode())>12000 or redact(diff)!=diff:
            return response("failed","DIFF_UNAVAILABLE")
        if snapshot(root)!=revision:
            return response("conflict","STALE_REVISION")
        review=self.review_id(principal,workspace,revision,head,remote,diff)
        if action=="review":
            if payload.get("cursor"):
                return response("failed","CURSOR_UNAVAILABLE")
            return response("ok","ok",head=head,remote_head=remote,diff=diff,review_id=review)
        if payload["review_id"]!=review:
            return response("conflict","STALE_REVIEW")
        if not self.validated(principal,workspace,revision):
            return response("denied","VALIDATION_REQUIRED")
        if action in ("push","publish") and payload["expected_remote_head"]!=remote:
            return response("conflict","STALE_REMOTE")
        if action=="publish" and head!=remote:
            return response("conflict","PUBLISH_REQUIRES_REMOTE_BASE")
        if action=="push" and git.review_diff():
            return response("conflict","DIRTY_WORKTREE")
        committed=False
        if action in ("commit","publish"):
            if not diff:
                return response("failed","NO_CHANGES")
            git.commit(payload["message"])
            new_head=git.head()
            if new_head==head:
                return response("failed","COMMIT_UNVERIFIED")
            head=new_head
            committed=True
            if action=="publish" and (git.review_diff(remote)!=diff or git.review_diff()):
                return response("partial","COMMIT_DIFF_CHANGED",head=head,committed=True,pushed=False)
        if action in ("push","publish"):
            try:
                # Adapter must use ordinary fast-forward push with atomic remote
                # expectation enforcement; no force or arbitrary remote URLs.
                git.push(expected_remote=remote,expected_head=head,expected_diff=diff)
                if git.remote_head()!=head:
                    raise RuntimeError("push not verified")
            except Exception:
                return response("partial" if committed else "failed","PUSH_UNVERIFIED",head=head,committed=committed,pushed=False)
            return response("ok","ok",head=head,remote_head=head,committed=committed,pushed=True)
        return response("ok","ok",head=head,committed=committed)
