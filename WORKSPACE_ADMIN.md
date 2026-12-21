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
