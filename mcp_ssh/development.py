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
        selected = self.changes.resolve_profile(alias,payload.get("profile"))
        required = self.changes.defaults.get(alias)
        receipts = self.changes.ledger.validation_receipts(principal,alias,revision)
        valid = self.workflow.validated(principal, alias, revision)
        if selected is not None:
            valid = valid and any(r["profile"] == selected for r in receipts)
        profile_info = [{"name": name, "steps": len(steps),
                         "commands": [step["argv"][0] for step in steps]}
                        for name, steps in sorted(profiles.items())]
        compact = action == "development_status" and not payload.get("detail",False)
        summary = git.status_summary() if compact else None
        info = {k:summary[k] for k in ("head","branch","dirty","sync_configured","publish_configured")} if compact else git.status()
        head = info["head"]
        known_base = None
        try:
            known_base = git.command("rev-parse", "--verify", "refs/mcp/approved-base").strip()
        except RuntimeError:
            pass
        base = payload.get("base_head", head)
        if base != head and not git.ancestor(base, head):
            return reply("conflict", "BASE_NOT_ANCESTOR", next_action="git/fetch")
        if compact and base == head:
            count,files,more = summary["changed_count"],summary["changed_files"],summary["more_files"]
            if any(redact(line)!=line for line in files):
                return reply("failed","STATUS_REDACTED")
            if snapshot(root)!=revision:
                return reply("conflict","STALE_REVISION")
            blocker = ("UNKNOWN_VALIDATION_PROFILE" if selected is not None and selected not in profiles else "REQUIRED_VALIDATION_PROFILE" if required and selected!=required else None if valid else "VALIDATION_PROFILE_REQUIRED" if selected is None else "VALIDATION_REQUIRED")
            data = dict(info,base_head=base,known_remote_base=known_base,validation={"valid":valid,"revision":revision,"profiles":profile_info,"selected_profile":selected,"receipts":receipts},blocker=blocker,publication="direct_or_connector" if info["publish_configured"] else "github_connector",changed_count=count,changed_files=files,more_files=more)
            return reply("ok","ok",data,"git/finalize" if info["dirty"] else None)
        try:
            manifest=git.manifest(base)
        except DiffUnavailable as exc:
            return reply("failed",str(exc),next_action="git/review")
        if snapshot(root)!=revision:
            return reply("conflict","STALE_REVISION",next_action="git/development_status")
        review_id=self.workflow.tree_review_id(principal,alias,revision,head,base,manifest)
        blocker = ("UNKNOWN_VALIDATION_PROFILE" if selected is not None and selected not in profiles else "REQUIRED_VALIDATION_PROFILE" if required and selected != required else None if valid
                   else "VALIDATION_PROFILE_REQUIRED" if selected is None else "VALIDATION_REQUIRED")
        data = dict(info, base_head=base, known_remote_base=known_base, review_id=review_id,
                    validation={"valid": valid, "revision": revision, "profiles": profile_info,
                                "selected_profile": selected, "receipts": receipts}, blocker=blocker,
                    publication="direct_or_connector" if info["publish_configured"] else "github_connector")
        if action == "development_status":
            summary=self.workflow.manifest_summary(manifest)
            data.update(changed_count=summary["changed_count"],changed_files=[item["status"]+" "+item["path"] for item in summary["files"]],
                        more_files=summary["more_files"],manifest=summary)
            return reply("ok","ok",data,"git/finalize" if manifest["files"] else None)
        if not manifest["files"]:
            return reply("failed","NO_CHANGES")
        mode = payload.get("mode", "bundle")
        if mode == "publish" and not info["publish_configured"]:
            mode = "bundle"
            data["publication_fallback"] = "DIRECT_PUBLICATION_NOT_AUTHORIZED"
        if mode != "bundle":
            if payload.get("review_id") != review_id:
                # Compatibility with an explicit legacy full-diff review.
                try:
                    diff=git.review_diff(base)
                except DiffUnavailable as exc:
                    return reply("failed",str(exc),next_action="git/review")
                if redact(diff)!=diff or payload.get("review_id")!=self.workflow.review_id(principal,alias,revision,head,base,diff):
                    return reply("conflict","STALE_REVIEW",next_action="git/review")
                review_id=payload["review_id"]
            elif manifest["publication_blocker"]:
                return reply("denied",manifest["publication_blocker"],dict(data,manifest=self.workflow.manifest_summary(manifest)),next_action="git/review")
            if mode == "publish" and base != payload.get("expected_remote_head"):
                return reply("denied", "PUBLICATION_BASE_MISMATCH", next_action="git/development_status")
            if not payload.get("message"):
                return reply("failed", "COMMIT_MESSAGE_REQUIRED")
        if mode == "bundle" and manifest["publication_blocker"]:
            return reply("denied",manifest["publication_blocker"],dict(data,manifest=self.workflow.manifest_summary(manifest)),next_action="git/review")
        if blocker == "UNKNOWN_VALIDATION_PROFILE":
            return reply("denied", blocker, data, "git/development_status")
        if required and selected != required:
            return reply("denied","REQUIRED_VALIDATION_PROFILE",data,"git/development_status")
        if not valid:
            if blocker != "VALIDATION_REQUIRED":
                return reply("denied", blocker, data, "git/development_status")
            child_id = "finalize-validation." + hashlib.sha256(req["request_id"].encode()).hexdigest()
            child = dict(version="1.0", workspace_id=alias, request_id=child_id,
                         action="run", expected_revision=revision, payload={"profile": selected})
            result = self.changes.run(principal,"validate",child,locked=True)
            if result["status"] != "ok" or not self.workflow.validated(principal,alias,revision) or not any(r["profile"] == selected for r in self.changes.ledger.validation_receipts(principal,alias,revision)):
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
        if snapshot(root) != revision or git.tree_identity(base)["tree"]!=manifest["tree"]:
            return reply("conflict", "STALE_REVISION", next_action="git/development_status")
        if not files or any(redact(item.get("content","")) != item.get("content","") for item in files):
            return reply("failed", "BUNDLE_REDACTED_OR_EMPTY")
        bundle = dict(parent_commit=base, workspace_revision=revision,
                      review_id=review_id, validation=data["validation"], files=files, tree=manifest["tree"],base_tree=manifest["base_tree"])
        encoded = canonical(bundle).encode()
        data["bundle_sha256"] = hashlib.sha256(encoded).hexdigest()
        if not payload.get("artifact_only",False) and len(canonical(dict(data,bundle=bundle)).encode()) <= 24000:
            data["bundle"] = bundle
            return reply("ok", "PUBLICATION_BUNDLE_READY", data, "github_connector")
        try:
            artifact = git.backend.artifact_store.save(principal,alias,encoded)
            if artifact["truncated"] or artifact["size_bytes"] != len(encoded) or redact(encoded.decode()) != encoded.decode():
                return reply("failed", "BUNDLE_ARTIFACT_INCOMPLETE")
        except ArtifactQuota:
            return reply("failed", "BUNDLE_ARTIFACT_QUOTA")
        return reply("ok", "PUBLICATION_BUNDLE_READY", data, "inspect/artifact",
                     artifacts=[{k:artifact[k] for k in ("id","kind","size_bytes")}], truncated=True)
