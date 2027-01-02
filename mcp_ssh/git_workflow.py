"""Git orchestration; requires trusted isolated Git adapter and validation evidence."""
import hashlib
import json
import re
from .revision import snapshot
from .contracts import ContractError
from .artifacts import redact, ArtifactQuota
from .git_adapter import GitAdapter, SyncRejected, DiffUnavailable, MAX_DIFF_BYTES

class GitWorkflow:
    def __init__(self,adapter,validated):
        self.adapter=adapter
        self.validated=validated
    def review_id(self,principal,workspace,revision,head,remote,diff):
        return hashlib.sha256(json.dumps([principal,workspace,revision,head,remote,diff],ensure_ascii=False).encode()).hexdigest()
    def tree_review_id(self,principal,workspace,revision,head,base,manifest):
        return "tree-v1."+self.review_id(principal,workspace,revision,head,base,
                              {"kind":"tree-v1","tree":manifest["tree"],"base_tree":manifest["base_tree"]})
    @staticmethod
    def manifest_summary(manifest):
        files=[]
        ordered = sorted(manifest["files"], key=lambda item: not item.get("redaction_required", False))
        for item in ordered[:50]:
            if len(json.dumps(files+[item],ensure_ascii=False).encode())>8000:
                break
            files.append(item)
        return dict(tree=manifest["tree"],base_tree=manifest["base_tree"],files=files,
                    changed_count=len(manifest["files"]),more_files=len(files)<len(manifest["files"]),
                    publication_blocker=manifest["publication_blocker"])
    def run(self,principal,workspace,root,req):
        action,payload=req["action"],req["payload"]
        revision=snapshot(root)
        def response(status,code,**data):
            return dict(status=status,summary=code,data=data)
        if action not in ("review","status","refs") and revision!=req["expected_revision"]:
            return response("conflict","STALE_REVISION")
        git=self.adapter
        if action=="status":
            data=git.status()
            if snapshot(root)!=revision:
                return response("conflict","STALE_REVISION")
            return response("ok","ok",**data)
        if action=="refs":
            prefix=payload.get("prefix","")
            if prefix and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}",prefix):
                return response("failed","INVALID_PREFIX")
            try:
                entries,more=git.refs(payload.get("kind","branches"),payload.get("limit",10),prefix)
            except RuntimeError:
                return response("failed","REFS_UNAVAILABLE")
            if snapshot(root)!=revision:
                return response("conflict","STALE_REVISION")
            return response("ok","ok",entries=entries,more=more)
        head=git.head()
        if action=="fetch":
            if getattr(git,"fetcher",None) is None:
                return response("denied","REMOTE_NOT_CONFIGURED")
            try:
                ref=git.fetch(payload["expected_remote_head"])
            except SyncRejected as exc:
                return response("conflict",str(exc))
            if git.head()!=head or git.command("rev-parse","--verify",ref).strip()!=payload["expected_remote_head"]:
                raise RuntimeError("fetch not verified")
            return response("ok","ok",head=head,remote_head=payload["expected_remote_head"],ref=ref)
        if action == "reconcile":
            target=payload["target_head"]
            info=git.status()
            if not info["branch"]:
                return response("conflict","BRANCH_REQUIRED")
            if getattr(git,"fetcher",None) is None:
                return response("denied","REMOTE_NOT_CONFIGURED")
            try:
                ref=git.fetch(target)
            except SyncRejected as exc:
                return response("conflict",str(exc))
            if git.command("rev-parse","--verify",ref).strip()!=target or git.head()!=head:
                raise RuntimeError("fetch not verified")
            if not git.ancestor(head,target):
                return response("conflict","NON_FAST_FORWARD")
            # Fetch must not change the local branch or working tree state.
            current = git.status()
            if current["branch"] != info["branch"] or current["dirty"] != info["dirty"]:
                return response("conflict","WORKSPACE_CHANGED_DURING_FETCH")
            if current["dirty"]:
                if not git.reconcile_identical(target):
                    return response("conflict","LOCAL_CHANGES_NOT_IDENTICAL")
            elif head!=target:
                git.merge_ff(target)
            if git.head()!=target or git.status()["dirty"]:
                raise RuntimeError("reconciliation not verified")
            return response("ok","ok",head=target,fast_forward=head!=target)
        if action in ("merge","tag"):
            target=payload["target_head"]
            if not git.commit_exists(target):
                return response("failed","COMMIT_NOT_FOUND")
            if action=="merge":
                info=git.status()
                if info["dirty"]:
                    return response("conflict","DIRTY_WORKTREE")
                if info["branch"] is None:
                    return response("conflict","BRANCH_REQUIRED")
                if not git.ancestor(head,target):
                    return response("conflict","NON_FAST_FORWARD")
                try:
                    git.merge_ff(target)
                except RuntimeError:
                    if snapshot(root)==revision:
                        return response("failed","MERGE_REFUSED")
                    raise
                if git.head()!=target or git.status()["dirty"]:
                    raise RuntimeError("merge not verified")
                return response("ok","ok",head=target,fast_forward=head!=target)
            name=payload["name"]
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}",name) or ".." in name or "//" in name:
                return response("failed","INVALID_TAG")
            try:
                git.tag(name,target)
            except RuntimeError:
                if snapshot(root)==revision:
                    return response("failed","TAG_REFUSED")
                raise
            if git.command("rev-parse","--verify","refs/tags/"+name).strip()!=target or git.head()!=head:
                raise RuntimeError("tag not verified")
            return response("ok","ok",head=head,tag=name,target_head=target)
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
        if action in ("branch","switch"):
            name=payload["name"]
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_/-]{0,127}",name) or "//" in name or name.endswith("/"):
                raise ContractError("invalid branch")
            if action=="switch":
                if git.status()["dirty"]:
                    return response("conflict","DIRTY_WORKTREE")
                if not git.branch_exists(name):
                    return response("failed","BRANCH_NOT_FOUND")
                try:
                    git.switch(name)
                except RuntimeError:
                    if snapshot(root)==revision:
                        return response("failed","SWITCH_REFUSED")
                    raise
                if git.status()["branch"]!=name:
                    raise RuntimeError("switch not verified")
            else:
                base=payload.get("base_head")
                if base is None:
                    git.branch(name)
                else:
                    if git.status()["dirty"]:
                        return response("conflict","DIRTY_WORKTREE")
                    if not git.commit_exists(base):
                        return response("failed","COMMIT_NOT_FOUND")
                    try:
                        git.branch(name,base)
                    except RuntimeError:
                        if snapshot(root)==revision:
                            return response("failed","BRANCH_REFUSED")
                        raise
                    if git.head()!=base or git.status()["branch"]!=name:
                        raise RuntimeError("branch not verified")
            return response("ok","ok",head=git.head())
        if action in ("push","publish") and isinstance(git,GitAdapter) and git.publisher is None:
            return response("denied","PUBLICATION_NOT_AUTHORIZED")
        local = isinstance(git,GitAdapter) and action in ("review","commit") and (payload.get("base_head") or git.publisher is None)
        if local:
            base=payload.get("base_head",head)
            if base!=head and not git.ancestor(base,head):
                return response("conflict","BASE_NOT_ANCESTOR")
            remote=None
        else:
            if isinstance(git,GitAdapter) and git.remote_reader is None:
                return response("failed","REMOTE_NOT_CONFIGURED")
            remote=git.remote_head()
            base=remote
        manifest=None
        tree_review=False
        want_manifest=action=="review" and (payload.get("format")=="manifest" or payload.get("paths"))
        try:
            if isinstance(git,GitAdapter) and (want_manifest or str(payload.get("review_id","")).startswith("tree-v1.")):
                manifest=git.manifest(base)
                tree_id=self.tree_review_id(principal,workspace,revision,head,base,manifest)
                tree_review=True
                if action!="review" and payload.get("review_id")!=tree_id:
                    return response("conflict","STALE_REVIEW")
            if want_manifest and not tree_review:
                return response("failed","MANIFEST_UNAVAILABLE")
            if tree_review and action!="review":
                if manifest["publication_blocker"]:
                    return response("denied",manifest["publication_blocker"],
                                    manifest=self.manifest_summary(manifest),
                                    validated=self.validated(principal,workspace,revision))
                diff=None
            elif want_manifest and not payload.get("paths"):
                diff=""
            else:
                diff=git.review_diff(base,paths=payload["paths"]) if want_manifest else git.review_diff(base)
        except DiffUnavailable as exc:
            return response("failed",str(exc))
        except RuntimeError:
            return response("failed","DIFF_OR_MANIFEST_UNAVAILABLE")
        if diff is not None:
            if not isinstance(diff,str):
                return response("failed","DIFF_INVALID")
            if len(diff.encode())>MAX_DIFF_BYTES:
                return response("failed","DIFF_TOO_LARGE")
            if redact(diff)!=diff:
                return response("failed","DIFF_REDACTED")
        if snapshot(root)!=revision:
            return response("conflict","STALE_REVISION")
        review=tree_id if tree_review else self.review_id(principal,workspace,revision,head,base,diff)
        if action=="review":
            if payload.get("cursor"):
                return response("failed","CURSOR_UNAVAILABLE")
            data=dict(head=head,remote_head=remote,base_head=base,diff=diff,review_id=review)
            if tree_review:
                data["manifest"]=self.manifest_summary(manifest)
            if len(diff.encode()) > 12000:
                backend = getattr(git, "backend", None)
                store = getattr(backend, "artifact_store", None)
                if store is None:
                    return response("failed","DIFF_ARTIFACT_UNAVAILABLE")
                try:
                    artifact = store.save(principal, workspace, diff.encode())
                    if artifact["truncated"] or artifact["size_bytes"] != len(diff.encode()):
                        return response("failed","DIFF_ARTIFACT_INCOMPLETE")
                except ArtifactQuota:
                    return response("failed","DIFF_ARTIFACT_QUOTA")
                except Exception:
                    return response("failed","DIFF_ARTIFACT_FAILED")
                data["diff"]=""
                outcome = response("ok","ok",**data)
                outcome.update(artifacts=[{k:artifact[k] for k in ("id","kind","size_bytes")}], truncated=True, next_action="inspect/artifact")
                return outcome
            return response("ok","ok",**data)
        if payload["review_id"]!=review:
            return response("conflict","STALE_REVIEW")
        if not self.validated(principal,workspace,revision):
            return response("denied","VALIDATION_REQUIRED")
        if action in ("push","publish") and payload["expected_remote_head"]!=remote:
            return response("conflict","STALE_REMOTE")
        if action=="publish" and head!=remote:
            return response("conflict","PUBLISH_REQUIRES_REMOTE_BASE")
        if action=="push" and (git.status()["dirty"] if tree_review else git.review_diff()):
            return response("conflict","DIRTY_WORKTREE")
        committed=False
        if action in ("commit","publish"):
            if (manifest["tree"]==manifest["base_tree"] if tree_review else not diff):
                return response("failed","NO_CHANGES")
            if isinstance(git,GitAdapter):
                if base!=head and not (git.status()["dirty"] if tree_review else git.review_diff()):
                    return response("failed","NO_WORKTREE_CHANGES")
                if tree_review:
                    git.commit(payload["message"],expected_tree=manifest["tree"])
                else:
                    git.commit(payload["message"],base=base,reviewed=diff)
            else:
                git.commit(payload["message"])
            new_head=git.head()
            if new_head==head:
                return response("failed","COMMIT_UNVERIFIED")
            head=new_head
            committed=True
            if tree_review:
                identity=git.tree_identity(head)
                if identity["tree"]!=manifest["tree"] or identity["base_tree"]!=manifest["tree"] or git.status()["dirty"]:
                    return response("partial","COMMIT_TREE_CHANGED",head=head,committed=True,pushed=False)
            elif (action=="publish" or isinstance(git,GitAdapter)) and (git.review_diff(base)!=diff or git.review_diff()):
                return response("partial","COMMIT_DIFF_CHANGED",head=head,committed=True,pushed=False)
        if action in ("push","publish"):
            try:
                # Adapter must use ordinary fast-forward push with atomic remote
                # expectation enforcement; no force or arbitrary remote URLs.
                if tree_review:
                    git.push(expected_remote=remote,expected_head=head,expected_tree=manifest["tree"])
                else:
                    git.push(expected_remote=remote,expected_head=head,expected_diff=diff)
                if git.remote_head()!=head:
                    raise RuntimeError("push not verified")
            except Exception:
                return response("partial" if committed else "failed","PUSH_UNVERIFIED",head=head,committed=committed,pushed=False)
            return response("ok","ok",head=head,remote_head=head,committed=committed,pushed=True)
        return response("ok","ok",head=head,base_head=base,committed=committed)
