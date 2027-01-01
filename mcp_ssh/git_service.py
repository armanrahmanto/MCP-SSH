"""Authorized Git service using trusted adapter and validation providers."""
import hashlib
from pathlib import Path

from .contracts import validate_request
from .disk_guard import execution_lock
from .git_workflow import GitWorkflow
from .replay import ReplayConflict
from .response_data import validate_action_response
from .revision import snapshot
from .development import DevelopmentWorkflow


def git_read_allowed(workspace):
    return "git_read" in workspace.policy.groups and "git" in workspace.policy.executables

class GitService:
    def __init__(self, registry, ledger, lock_root, adapter_factory, validated, *, changes=None):
        self.registry, self.ledger = registry, ledger
        self.lock_root = Path(lock_root).resolve(strict=True)
        self.adapter_factory, self.validated = adapter_factory, validated
        self.changes=changes

    def run(self, principal, tool, req):
        validate_request("git", req)
        def envelope(status, summary, revision=None, data=None, *, artifacts=None, truncated=False, next_action=None):
            result = dict(version="1.0", request_id=req["request_id"],
                          status=status, summary=summary, revision=revision,
                          diagnostics=[], artifacts=artifacts or [], truncated=truncated,
                          next_action=next_action, data=data or {}, cursor=None)
            validate_action_response("git", req["action"], result)
            return result
        try:
            workspace = self.registry.authorize(principal, req["workspace_id"])
        except PermissionError:
            return envelope("denied", "DENIED")
        if not git_read_allowed(workspace):
            return envelope("denied","GIT_NOT_AUTHORIZED")
        root = workspace.root
        if self.lock_root.is_relative_to(root) or root.is_relative_to(self.lock_root):
            return envelope("denied", "STATE_OVERLAP")
        lock = self.lock_root / hashlib.sha256(str(root).encode()).hexdigest()
        mutation = req["action"] not in ("review","status","refs","development_status")
        try:
            lock.mkdir(mode=0o700, exist_ok=True)
            with execution_lock(lock):
                if mutation:
                    previous = self.ledger.reserve(principal, "git", req)
                    if previous is not None:
                        validate_action_response("git", req["action"], previous)
                        return previous
                try:
                    adapter = self.adapter_factory(principal, req["workspace_id"], workspace)
                    workflow = GitWorkflow(adapter, self.validated)
                    if req["action"] in ("development_status","finalize"):
                        outcome = DevelopmentWorkflow(workflow,self.changes).run(principal,root,req)
                    else:
                        outcome = workflow.run(principal, req["workspace_id"], root, req)
                    result = envelope(outcome["status"], outcome["summary"],
                                      snapshot(root), outcome["data"], artifacts=outcome.get("artifacts"),
                                      truncated=outcome.get("truncated",False), next_action=outcome.get("next_action"))
                    if mutation:
                        self.ledger.finish(principal, "git", req, result)
                    return result
                except Exception:
                    return envelope("failed", "RECONCILIATION_REQUIRED" if mutation else ("STATUS_UNAVAILABLE" if req["action"]=="status" else "REFS_UNAVAILABLE" if req["action"]=="refs" else "REVIEW_UNAVAILABLE"))
        except ReplayConflict:
            return envelope("conflict", "REPLAY_CONFLICT")
        except Exception:
            return envelope("failed", "GIT_UNAVAILABLE")
