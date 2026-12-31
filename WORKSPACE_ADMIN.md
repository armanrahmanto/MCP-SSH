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


## Owner fallback: grant static commands in one maintenance operation

Use this when native approval returns USER_APPROVAL_UNAVAILABLE. Do not retry elicitation repeatedly. COMMAND_NOT_APPROVABLE_OR_INSTALLED also means the command may be absent from the curated policy, even when installed. Read the deployed command_policy.py GROUPS and USER_APPROVABLE first. Static permission requires both the group and executable name; adding a name alone cannot enable an unknown command. Do not grant shells, sudo or unrestricted network access.

For the standard v2 stage deployment, the owner can run the following as root when all MCP jobs and other administrative operations are idle. Adapt the workspace, group and executable names to the reviewed deployed policy. This example grants Rust only to WANUSADA. It preserves other workspaces and the approval epoch.

```bash
bash <<'BASH'
set -Eeuo pipefail
CFG=/opt/mcp-ssh-v2-stage/mcp-tunnel.json
WS=wanusada
GROUP=rust
COMMANDS=(cargo rustc rustfmt)
test -f "$CFG"
for cmd in "${COMMANDS[@]}"; do
    runuser -u mcpdev -- env PATH=/usr/bin:/bin which "$cmd"
done
BACKUP=$(mktemp "${CFG}.backup.XXXXXX")
cp -a "$CFG" "$BACKUP"
python3 - "$CFG" "$WS" "$GROUP" "${COMMANDS[@]}" <<'PY'
import json, os, stat, sys, tempfile
from pathlib import Path
p = Path(sys.argv[1])
ws, group, *commands = sys.argv[2:]
s = p.lstat()
assert stat.S_ISREG(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022
data = json.loads(p.read_text())
w = data["workspaces"][ws]
w["groups"] = sorted(set(w["groups"]) | {group})
w["executables"] = sorted(set(w["executables"]) | set(commands))
fd, tmp = tempfile.mkstemp(dir=p.parent)
try:
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
        os.fchown(f.fileno(), s.st_uid, s.st_gid)
        os.fchmod(f.fileno(), stat.S_IMODE(s.st_mode))
    os.replace(tmp, p)
finally:
    if os.path.exists(tmp):
        os.unlink(tmp)
PY
if ! systemctl restart mcp-tunnel.service ||
   ! systemctl is-active --quiet mcp-tunnel.service; then
    cp -a "$BACKUP" "$CFG"
    systemctl restart mcp-tunnel.service
    exit 1
fi
echo "CONFIG UPDATED; backup: $BACKUP"
BASH
```

After reconnect, inspect the workspace for its current revision and run one execute batch with fresh request ID and that expected_revision: cargo --version, rustc --version, rustfmt --version, cargo clippy --version. Require exit code zero for each. Then run cargo check --workspace --offline to distinguish dependency/cache problems from permission failures. Service active alone is not acceptance. If the connector smoke fails due to the policy change, owner restores the backup and restarts during an idle window. To revoke static permissions remove only the intended names/group (preserve other required commands); existing interactive grants are separate and epoch changes revoke them globally.

Clippy uses cargo clippy, not a separate cargo-clippy grant. pg_isready is not in the current reviewed groups or curated approval list; installation alone is insufficient and direct support requires a reviewed policy change. Do not bypass this through an interpreter. Missing offline dependencies require separate owner-approved dependency provisioning, not broader command or network privileges.

Verified incident (2026-12-27): WANUSADA static Rust policy applied by owner; actual connector version checks 4/4 exit zero, Cargo/rustc 1.93.1, rustfmt 1.8.0, Clippy 0.1.93. Offline cargo check reached Cargo but failed on missing askama. No build success or PostgreSQL access claimed.


## V3 U1 candidate: opt-in global command policy

Existing configuration remains the default. Before activating a reviewed U1 release, on an idle server use its normal Python environment and trusted host config path:

```sh
python -m mcp_ssh /path/to/host-config.json --preview-global-policy
```

This emits a read-only report of proposed union of eligible legacy static commands, per-workspace static before/after sets, unknown/unresolved entries, and scoped approval records (when the existing ledger is readable). It does not modify config, grants, jobs, or workspace data. Review every added/removed command, resolve unknown entries, and do not proceed if approval inventory is unavailable. Catalog is not a substitute for actual host config. The old approval records are not transferred. The preview does not test command installation or execution in a sandbox.

After owner review, back up existing config and release, then add the reviewed `global_command_policy` JSON object containing `revision` (nonempty version string), `groups` and `executables`. The preview placeholder revision must be replaced by an owner-chosen reviewed release/policy identifier. Root ownership is required. Do not remove old workspace lists: global groups and executables replace their non-Git policy in this mode; existing Git eligibility remains per workspace. This intentionally extends approved static coding commands to validate and patch validation as well as execute. Interactive grants remain execute-only, and new native elicitation explicitly states global scope across authorized workspaces. Host admin/shell and Git publication are not included. Existing sandbox, resource, cache, database and Git target controls remain unchanged. Revocation: change global policy revision or approval epoch; remove the global section to return to legacy scope and old static configuration; do not reuse a previously revoked revision/epoch. Existing legacy approval records remain for rollback, subject to the original epoch.

Activate only during reviewed deployment with no pending jobs, backup and rollback. Actual host policy, command availability, migration preview, connector native elicitation and real cross-workspace execution still require acceptance. No automatic policy deployment or new root access.


## V3 U2 candidate: per-workspace Python environment

Legacy workspaces have no new required fields. For an opted-in workspace with an already provisioned private cache, the trusted root-owned config may add `"environment": {"revision": "owner-reviewed-venv-1", "python_venv": true}`. The fixed location is the cache's direct child `python-venv` (not work, validation scratch, vendor or source). It must be an owner-controlled read-only runtime, prepared offline with the server's /usr/bin Python (prefer venv --copies for portability), no system-site packages, all members owned by root, without group/other write, special files, nested mounts or escaping symlinks. The service needs read/traverse access. Standard interpreter symlinks into /usr/bin are allowed. No automatic venv creation, activation script, pip install, arbitrary host path or arbitrary env var injection. Owner provisioning is still required; U3 may add authorized provisioning later.

The runner binds just that venv read-only at /venv for the selected workspace, maps approved python/python3 to /venv/bin/python and pytest to /venv/bin/python -m pytest; use python -m pip for inspection, not runtime mutation. PATH precedence is set only for mapped Python commands, never as a general replacement of git/cargo/node. Console scripts with host-specific absolute shebangs are not supported directly; use Python module invocation for supported packages. Rust and Node retain their existing per-workspace cache configuration and host toolchains. Alternate Rust/Node binary/runtime selection is deferred pending concrete host need and tests. An unavailable runtime is not silently replaced with system Python.

Formal validation uses the same immutable venv and existing clean writable scratch. Source revision unchanged; validation evidence for opted-in environments is keyed by context identity, and a newly configured revision does not inherit legacy validation evidence. Job submission persists a context digest and rechecks workspace/policy/context before executing. Legacy job results and evidence tables are unchanged. Do not mutate a registered runtime while the service is running; stop idle jobs, provision a new verified runtime, use a fresh revision and restart via the reviewed rollout/rollback process. Rollback to legacy config removes the environment field (do not delete existing data or reuse a revoked runtime revision).

Local tests exercise two actual distinct Python fixture environments and verify sandbox arguments, clean cache, denial of escaping symlinks, scoped validation evidence and changed job context. The local executor's bubblewrap namespace probe was denied; actual delegated runtime and WANUSADA regression smoke must be checked during staging. This is not installation or production activation.


## V3 U2-G candidate: additive Git operations

Same v1.0 git tool and workspace authorization. Existing request shapes remain valid; connector refresh is required only to discover new actions. Each mutation requires a fresh request ID and current expected_revision. No changes to remote credentials, workspace registration, or publication privileges.

| Action | Payload | Behavior |
| --- | --- | --- |
| fetch | expected_remote_head (exact SHA-1 from approved remote) | Imports only configured base branch into refs/mcp/approved-base; does not checkout, merge, or change tracked/untracked working files. May update FETCH_HEAD and object store. Rejects stale remote and non-fast-forward updates to the dedicated ref. |
| branch | name, optional base_head (exact local commit) | Legacy behavior unchanged if omitted; explicit base requires clean worktree and refuses ignored-file overwrite. |
| merge | target_head (exact local commit) | Local fast-forward only, clean attached branch, no forced overwrite or divergent merge. Run validation/review before publishing newly integrated tree. |
| tag | name, target_head (exact local commit) | Creates local lightweight tag; no overwrite, tag push or deletion. |
| refs | optional kind (branches/tags), prefix, limit (1–20) | Bounded read-only listing with more flag; use narrower prefix if more/oversized output. Not arbitrary full pagination. |

Use fetch while working on a feature to obtain the exact approved base, then create a clean integration branch from that commit for imported external-AI work. The prior dirty feature remains untouched by fetch, but branch switching still waits for a clean worktree. For multiple diverged feature branches use review/import on a new integration branch or GitHub PR; do not force merge or rewrite history. GitHub connector remains the reviewed PR/CI/merge path; configured direct publication still requires prior review, validation and exact remote head. Existing diff review already supports artifact paging up to the bounded 256 KiB; no limit change. Arbitrary remote refs, divergent automatic merges, stash/pop, submodule network updates and multi-commit direct push are deferred for separately reviewed needs. No generic shell/Git mutation allowlist or host changes.


## V3 U4-G: opt-in public network probes

Ordinary execute/validate remain offline in the Bubblewrap network namespace. A separate optional `network` MCP tool uses only administrator-defined public endpoints per authorized workspace. It performs HTTPS GET (bounded JSON body, no redirects) or WSS opening handshake (validates the accept header, closes immediately; no subscription or ongoing data stream). It does not give network access to arbitrary project Python, shell or build code. The trusted non-root MCP service launches a fixed isolated-Python stdlib worker with a 12-second total timeout; no proxy environment, authentication headers, arbitrary caller URL, request body, or exchange mutation. DNS results must all be public; the verified IP addresses are used directly for TLS with hostname verification. At most one probe can run per MCP process. Response text is untrusted external data. Configure only public read-only URLs (never credentials, API keys, private endpoints, or write actions); this is a diagnostic path, not a trading transport or a VPN.

After reviewed release and staging, the owner may separately add the following top-level entry to the existing root-owned host JSON configuration (example only; do not replace the whole config):

```json
"network_access": {
  "tradingsystem": {
    "binance_futures_time": "https://fapi.binance.com/fapi/v1/time",
    "binance_futures_ws": "wss://fstream.binance.com/market/ws/btcusdt@aggTrade"
  }
}
```

Legacy discovery is unchanged when the section is absent. Review exact aliases and endpoint URLs, preserve the previous config/release, use a quiet window and an independently accessible owner recovery channel. After activation and connector refresh: `network/catalog` payload `{}` for workspace `tradingsystem`, then `network/probe` payload `{"endpoint":"binance_futures_time"}` and `{"endpoint":"binance_futures_ws"}`; envelope includes `version`, `workspace_id`, `request_id`, `action`, `payload` (no revision mutation). Require HTTP 200 with expected JSON and WSS 101 on the actual VPS; verify another authorized but not configured workspace is denied and an unlisted alias is denied. Confirm normal execute remains sandboxed. An HTTP failure reports HTTP status; DNS, TLS, timeout, address-denied and WebSocket handshake errors are distinct. Remove this config section and reconnect to disable the tool; do not alter existing workspace state or replay history. Host service/systemd policy may still deny egress. No live credentials or LIVE testing.

## V3 U4-H: opt-in development shell and runtime HTTPS/WSS

This candidate keeps the existing network-probe tool and the Bubblewrap network namespace. Shell scripts run using the existing execute tool with argv `["bash","script.sh"]` or `["sh","script.sh"]`; no host terminal or new tool. The static `shell` group can be enabled for particular workspaces or included in the existing owner-reviewed global command policy. Shells are not eligible for conversational native approval. Use the global policy preview first, preserve existing required commands and Git authorization, then explicitly add `shell` and `bash`, `sh` to the reviewed global groups/executables (fresh revision). This is permission for sandboxed arbitrary script logic, including child programs, not host administration.

For an authorized development workspace, add an optional root-owned **workspace entry** field (not the top-level diagnostic policy):
```json
"runtime_network": {
  "revision": "tradingsystem-dev-egress-1",
  "hosts": ["fapi.binance.com", "fstream.binance.com"]
}
```
The exact lowercase DNS names are owner-reviewed; wildcard, IP literal and non-443 CONNECT are rejected. Python, pytest, bash and sh receive standard HTTP(S) proxy variables, but the proxy accepts HTTPS/WSS CONNECT only. Other top-level commands and unconfigured workspaces remain offline. Python urllib and requests use the environment; aiohttp needs `trust_env=True` or its explicit proxy option, and WS libraries must support HTTP CONNECT (configure explicitly if needed). No SOCKS, raw sockets, user DNS, plain HTTP or arbitrary port. TLS verification remains the application's responsibility; a read-only host CA bundle is bound into the network-enabled sandbox. The broker pins resolved public IPs and rejects non-public addresses. It creates only a private per-step Unix socket, shares no host network namespace, and runs in the step cgroup with bounded connections and lifetime. The in-sandbox bridge listens only on isolated loopback. Revocation/change requires a fresh policy revision and reviewed idle restart; opted-in validation/job context changes, legacy context identity is preserved.

**Important:** HTTPS CONNECT is encrypted application traffic. The broker authorizes a public destination hostname/port, not URL paths, methods, TLS SNI, or application semantics. It cannot prevent a client with exchange credentials from submitting a write to an allowed host. Never supply live trading credentials, secrets or private API keys to development workspaces; TradingSystem PAPER/LIVE gates remain unchanged. This is not an exchange execution gateway or persistent production network service. No credentials are injected by this feature. The earlier U4-G tool remains the restricted read-only diagnostics path.

After exact-revision CI, run the separate VPS staging gate as the non-root service identity in a delegated test cgroup with a dedicated empty test volume: `MCP_REQUIRE_RUNTIME_NETWORK=1 MCP_TEST_CGROUP=... MCP_TEST_VOLUME=... python -m unittest discover -s tests -p test_runtime_network.py -v`. It exercises actual bash script execution, offline default, urllib Binance time HTTPS, denied host, direct socket isolation, and a public WSS data frame. Do not deploy before this passes. Back up exact previous package, schemas and config; review the global policy preview and opt-in network hosts separately; no active jobs. Use the existing owner-only cutover and rollback workflow with the exact reviewed commit, preserve pending receipts and existing service identity. Connector refresh and actual TradingSystem script/REST/WSS checks follow activation; verify other projects remain offline. Remove the workspace runtime policy or global shell group on revocation; do not reset state.
