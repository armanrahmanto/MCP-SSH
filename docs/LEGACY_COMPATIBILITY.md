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
