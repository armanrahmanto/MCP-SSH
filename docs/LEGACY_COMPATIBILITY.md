# Legacy interface baseline
Observed connector-advertised tools on 2026-12-20 (not raw MCP wire schema):
- ping(), system_info(), test_execution(), system_status()
- list_files(path=".")
- read_file(path, start=1, lines=200)
- write_file(path, content)
- execute_command(args: string[], cwd=".", timeout=120)
Owner decision: preserve the existing tunnel, endpoint and authentication. Validate v2 separately before the owner manually replaces the backend as administrator; refresh the connector tools after replacement. No new tunnel or automatic production update. Do not silently translate legacy writes into v2 without revision/idempotency. Actual wire schemas and harmless behavior comparison remain M0/M1 gate items; no live write or execution tests performed here.
Response data schema uses action context supplied by dispatcher. Runtime must bind response to request ID, authorization, revision and actual evidence; schema validation alone does not prove execution.

## STDIO bootstrap
Run as the existing unprivileged service account from a trusted release directory:
`python -B -m mcp_ssh /path/to/host.json`. This supplies a FastMCP STDIO backend to the existing authenticated transport; the host, not a tool caller, supplies identity and registry. Keep the configuration outside all project workspaces, owned by the administrator, not group/world writable. Example (illustrative paths, no credentials):
```json
{
  "principal": "developer",
  "state_directory": "/path/to/private-state",
  "delegated_root": "/path/to/delegated-cgroup",
  "workspaces": {
    "demo": {"root": "/path/to/dedicated-workspace", "groups": ["python", "inspection", "git_read"], "executables": ["python3", "ls", "git"]}
  },
  "profiles": {"demo": {"unit": [{"argv": ["python3", "-B", "-m", "unittest", "discover"]}]}},
  "remote_targets": {}
}
```
Optional remote targets use workspace keys with HTTPS `url`, `branch` and optional trusted executable `credential_helper`; do not put tokens in JSON. Without remote targets, use the GitHub connector for Git operations. The existing tunnel command must be verified before swapping it; preserve its identity, auth and transport. Do not enable production until host provisioning and runtime gates pass. Rollback by restoring the backed-up backend command/configuration; never change tunnel identity.

## Existing service integration (owner-run, not activated)
The host audit confirms the existing backend is Python STDIO, spawned by the tunnel's non-root service; no tunnel credentials were read. Current systemd supports DelegateSubgroup. Configure a service-specific drop-in (only at cutover):
```ini
[Service]
Delegate=cpu memory pids
DelegateSubgroup=tunnel
```
Retain existing user, ExecStart, authentication, hardening and tunnel ID. With this drop-in all tunnel processes stay in the tunnel leaf, while the v2 backend prepares a sibling `mcp-ssh-steps` cgroup under the same delegated service. The JSON delegated_root must be the absolute service cgroup path plus `/mcp-ssh-steps`. The existing STDIO backend entrypoint can be replaced by an administrator-owned launcher invoking the existing Python environment with `-B -m mcp_ssh --prepare-delegation /path/to/host.json` from an administrator-owned release directory. The flag requires the expected service subgroup and bounded dedicated workspace mounts; no fallback. Do not use an existing shared workspace filesystem directly; provide a persistent bounded mount per approved project and keep originals untouched. No credentials in release/config; use GitHub connector if remote publication is not provisioned.
Before cutover: verify the updated transient-runtime helper with identical DelegateSubgroup topology, prepare the new release/host JSON and workspace mounts, backup the exact legacy entrypoint and existing service drop-ins, review scope and verify remaining M9/M10 gates. On rollback, stop/restart only the tunnel service after restoring the original entrypoint and removing only the new drop-in; daemon-reload required. Preserve existing tunnel identity and configuration. Refresh connector tools after either cutover or rollback. Do not run an automatic restart or replace files from MCP.
