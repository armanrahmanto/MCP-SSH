# Workspace onboarding from MCP-SSH

One-time owner setup (from a trusted reviewed checkout outside any MCP workspace):
create a JSON approval file with your allowed repository aliases, for example:

```json
{
  "tradingsystem": {"repo": "armanrahmanto/TradingSystem", "branch": "develop", "size": 1024},
  "forex-ea-lab": {"repo": "KebondalemKTA/Forex-EA-Lab", "branch": "main", "size": 1024}
}
```

Run as root: `bash scripts/install_workspace_admin.sh /root/approved-workspaces.json`.
The existing mcpdev GitHub read access must already work. Deploy the reviewed server separately using the existing deployment gate, then refresh connector tools. Never install from an agent-writable checkout. The root-only helper is not a sudo rule and cannot accept arbitrary commands. Approval applies to the existing single authenticated MCP principal, not individual chats.

MCP usage (all requests retain version 1.0 and a unique request_id):
- workspace/catalog, any workspace_id, payload {}: list approved aliases.
- workspace/provision, workspace_id=approved alias, payload {}: create if missing or enable Git if registered; running means accepted, not yet ready.
- workspace/provision_status, same alias, payload {}: check latest result after reconnect; ready means both registered and pull-only target verified. Then workspace/inspect and git/status.
- GitHub connector still handles PR/CI/merge. No push authorization is added.

Provisioning can restart the existing tunnel; finish concurrent coding jobs first. If declined, use an approved alias; if failed, the owner can inspect `journalctl -u mcp-ssh-workspace-admin.service` and existing workspace status, restore Git access and retry with a new request ID. The latest result per alias is retained, not a history. A running status after broker death is intentionally not retried; owner must inspect the service, config and mounts, and only after ensuring no manager operation is active, remove that alias's result file in /var/lib/mcp-ssh-admin/results before re-requesting. No workspace files are removed by this recovery. If upgrading broker code or approval catalog, wait for active jobs to finish, update via the owner installer, and restart broker service if active. To disable delegation, stop both socket and service when idle. Never remove existing workspace data just to recover a request.

## Execute allowlist approvals
After the reviewed server is deployed, verify the MCP client's native elicitation UI actually asks the human rather than auto-answering. Only then the owner can set `"command_approval_epoch": "v1"` in the root-owned host JSON configuration and restart the service once. Without this setting, interactive grants are disabled. The owner can revoke all interactive grants by changing the epoch, or disable them by removing it (use a fresh epoch when re-enabling).
When execute/run returns COMMAND_APPROVAL_REQUIRED, call execute/authorize with the same workspace ID, a new request ID and payload such as `{"commands":["rg","pytest"]}`. The client asks for human consent to persist these exact executable names for that workspace. If accepted, retry execute/run with a fresh request ID and current revision. No permission is added if declined, canceled, unsupported, or command not installed/eligible. No command runs during authorize. Grants cover future arguments subject to existing sandbox and policy checks; commands can modify files and invoke programs inside the sandbox. Git stays in the existing Git service, shell/admin/network access is not added. This modifies neither validation profiles nor patch permissions. Do not substitute an agent-supplied yes if native human approval is unavailable; the owner can still update the static policy in the existing host configuration.

## Normal Git workflow with GitHub connector
1. On a clean approved base branch, use git/sync with the exact base head obtained from GitHub. Create a local feature branch with git/branch before coding.
2. Patch and validate, then git/review with payload `{"base_head":"<full GitHub base SHA>"}` (omit base_head to review relative to local HEAD on pull-only workspaces). The complete bounded text diff includes untracked nonignored files. Failure on binary, redacted or oversized output is explicit; split work into reviewed changes rather than bypassing it.
3. After reviewing, git/commit with message, review_id, same base_head (if supplied), and current revision. Local commit is not a GitHub push.
4. Use the GitHub connector to create the feature branch/commit from that base with the reviewed file contents and deletions, verify diff, and create/review/merge PR. Connector commit SHA may differ from local commit. Do not force sync a divergent local feature branch.
5. Use git/switch with the existing base branch name and current revision, then git/sync with exact new GitHub base head. The local feature branch remains intact; ignored files are never overwritten by switch.
