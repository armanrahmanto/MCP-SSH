"""Integrated finalization over the existing locked Git and validation services."""
import hashlib
from .artifacts import redact, ArtifactQuota
from .git_adapter import DiffUnavailable
from .replay import canonical
from .revision import snapshot


class DevelopmentWorkflow:
    def __init__(self, workflow, changes):
        self.workflow, self.changes = workflow, changes

    def run(self, principal, root, req):
        action, payload, alias = req["action"], req["payload"], req["workspace_id"]
        git = self.workflow.adapter
        revision = snapshot(root)

        def reply(status, summary, data=None, next_action=None, **extra):
            return dict(status=status, summary=summary, data=data or {}, next_action=next_action, **extra)

        if action == "finalize" and req["expected_revision"] != revision:
            return reply("conflict", "STALE_REVISION", next_action="git/development_status")
        if self.changes is None:
            return reply("failed", "FEATURE_UNAVAILABLE")
        profiles = self.changes.profiles.get(alias, {})
        selected = payload.get("profile")
        if selected is None and len(profiles) == 1:
            selected = next(iter(profiles))
        receipts = self.changes.ledger.validation_receipts(principal,alias,revision)
        valid = self.workflow.validated(principal, alias, revision)
        if payload.get("profile") is not None:
            valid = valid and any(r["profile"] == selected for r in receipts)
        profile_info = [{"name": name, "steps": len(steps),
                         "commands": [step["argv"][0] for step in steps]}
                        for name, steps in sorted(profiles.items())]
        info = git.status()
        head = info["head"]
        known_base = None
        try:
            known_base = git.command("rev-parse", "--verify", "refs/mcp/approved-base").strip()
        except RuntimeError:
            pass
        base = payload.get("base_head", head)
        if base != head and not git.ancestor(base, head):
            return reply("conflict", "BASE_NOT_ANCESTOR", next_action="git/fetch")
        try:
            diff = git.review_diff(base)
        except DiffUnavailable as exc:
            return reply("failed", str(exc), next_action="git/review")
        if redact(diff) != diff:
            return reply("failed", "DIFF_REDACTED")
        if snapshot(root) != revision:
            return reply("conflict", "STALE_REVISION", next_action="git/development_status")
        review_id = self.workflow.review_id(principal, alias, revision, head, base, diff)
        blocker = ("UNKNOWN_VALIDATION_PROFILE" if selected is not None and selected not in profiles else None if valid
                   else "VALIDATION_PROFILE_REQUIRED" if selected is None else "VALIDATION_REQUIRED")
        data = dict(info, base_head=base, known_remote_base=known_base, review_id=review_id,
                    validation={"valid": valid, "revision": revision, "profiles": profile_info,
                                "selected_profile": selected, "receipts": receipts}, blocker=blocker,
                    publication="direct_or_connector" if info["publish_configured"] else "github_connector")
        if action == "development_status":
            # A bounded file summary, not a source dump. Exact path/mode/content
            # is in the publication bundle.
            headers = [line for line in diff.splitlines() if line.startswith("diff --git ")]
            summary = []
            for line in headers[:50]:
                if len(canonical(summary+[line]).encode()) > 4096:
                    break
                summary.append(line)
            data.update(changed_count=len(headers), changed_files=summary,
                        more_files=len(headers)>len(summary))
            return reply("ok", "ok", data, "git/finalize" if diff else None)
        if not diff:
            return reply("failed", "NO_CHANGES")
        mode = payload.get("mode", "bundle")
        if mode == "publish" and not info["publish_configured"]:
            mode = "bundle"
            data["publication_fallback"] = "DIRECT_PUBLICATION_NOT_AUTHORIZED"
        if mode != "bundle":
            if payload.get("review_id") != review_id:
                return reply("conflict", "STALE_REVIEW", next_action="git/review")
            if mode == "publish" and base != payload.get("expected_remote_head"):
                return reply("denied", "PUBLICATION_BASE_MISMATCH", next_action="git/development_status")
            if not payload.get("message"):
                return reply("failed", "COMMIT_MESSAGE_REQUIRED")
        if blocker == "UNKNOWN_VALIDATION_PROFILE":
            return reply("denied", blocker, data, "git/development_status")
        if not valid:
            if blocker != "VALIDATION_REQUIRED":
                return reply("denied", blocker, data, "git/development_status")
            child_id = "finalize-validation." + hashlib.sha256(req["request_id"].encode()).hexdigest()
            child = dict(version="1.0", workspace_id=alias, request_id=child_id,
                         action="run", expected_revision=revision, payload={"profile": selected})
            result = self.changes.run(principal,"validate",child,locked=True)
            if result["status"] != "ok" or not self.workflow.validated(principal,alias,revision):
                return reply("failed", "VALIDATION_FAILED", dict(data, validation_result=result["summary"]),
                             "git/development_status", artifacts=result["artifacts"])
            if snapshot(root) != revision:
                return reply("conflict", "STALE_REVISION", next_action="git/development_status")
        data["validation"].update(valid=True, reused=valid,
                                  receipts=self.changes.ledger.validation_receipts(principal,alias,revision))
        data["blocker"] = None
        if mode != "bundle":
            inner_payload = {"message":payload["message"], "review_id":review_id}
            if mode == "publish":
                inner_payload["expected_remote_head"] = payload["expected_remote_head"]
            else:
                inner_payload["base_head"] = base
            return self.workflow.run(principal,alias,root,dict(req,action=mode,payload=inner_payload))
        try:
            files = git.publication_files(base)
        except DiffUnavailable as exc:
            return reply("failed", str(exc), next_action="git/review")
        if snapshot(root) != revision:
            return reply("conflict", "STALE_REVISION", next_action="git/development_status")
        if not files or any(redact(item.get("content","")) != item.get("content","") for item in files):
            return reply("failed", "BUNDLE_REDACTED_OR_EMPTY")
        bundle = dict(parent_commit=base, workspace_revision=revision,
                      review_id=review_id, validation=data["validation"], files=files)
        encoded = canonical(bundle).encode()
        data["bundle_sha256"] = hashlib.sha256(encoded).hexdigest()
        if len(canonical(dict(data,bundle=bundle)).encode()) <= 24000:
            data["bundle"] = bundle
            return reply("ok", "PUBLICATION_BUNDLE_READY", data, "github_connector")
        try:
            artifact = git.backend.artifact_store.save(principal,alias,encoded)
            if artifact["truncated"] or artifact["size_bytes"] != len(encoded) or redact(encoded.decode()) != encoded.decode():
                return reply("failed", "BUNDLE_ARTIFACT_INCOMPLETE")
        except ArtifactQuota:
            return reply("failed", "BUNDLE_ARTIFACT_QUOTA")
        return reply("ok", "PUBLICATION_BUNDLE_READY", data, "inspect/artifact",
                     artifacts=[artifact], truncated=True)
