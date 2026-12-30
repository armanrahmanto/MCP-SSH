# U3-A — optional read-only host context

Legacy configuration and its eight v1.0 tools are unchanged. A separate ninth tool, `host`, appears only if the trusted root-owned server configuration explicitly contains this policy. It uses the authenticated server principal, not a workspace, and never inherits host authority from the global coding allowlist. Example (merge into existing config; do not replace it):

```json
"host_diagnostics": {
  "operations": ["memory", "disk", "uptime", "vmstat", "processes", "sockets", "interfaces"],
  "services": ["mcp-tunnel.service"]
}
```

The example unit must be verified and approved by the owner; no default units or operations are granted. Omit the section to disable. Restart/refresh only during reviewed staging or cutover, retaining the configuration backup and existing service fallback.

```json
{"version":"1.0","target":"host","request_id":"h1","action":"catalog","payload":{}}
{"version":"1.0","target":"host","request_id":"h2","action":"diagnose","payload":{"operations":["memory","disk","uptime","vmstat"]}}
{"version":"1.0","target":"host","request_id":"h3","action":"service_status","payload":{"service":"mcp-tunnel.service"}}
```

Every operation must be approved before any command in a diagnostic batch runs. Commands use fixed absolute Linux executable paths (root-owned, non-writable resolved executable and ancestors), fixed argv, no shell, no custom path, no inherited environment, cwd / and non-root daemon identity. Each command has a 3-second timeout, 16 KiB capture limit and 3,000-byte result limit; timeout, incomplete output, unavailable executable and nonzero exit are reported without raw stderr. One diagnostic batch per server process, max seven operations; read-only requests need no mutable revision or replay ledger. The result uses the familiar envelope with revision null and no artifact. Partial means at least one command failed; a failed command's output is suppressed rather than silently clipped. No raw journal, environment, process arguments, process names, credentials, or systemctl status dump. Disk is local-only with mount destinations, processes report top 25 RSS (if full enumeration fits the capture bound), sockets report aggregates, interfaces report IP addresses; enable only for a trusted host principal. Exact service status uses fixed systemd properties, not arbitrary units or arguments. The command runner requires a normal Linux system layout; absent tools fail explicitly. Systemd isolation may limit what the service sees.

Next U3-B: separately reviewed bounded broker operations for approved service restart and package/dependency provisioning, audit/receipts durable across tunnel restart, recovery and owner authorization; raw logs require a separate safe policy. No root shell, arbitrary sudo, auto-install, arbitrary host file access or fake workspace. Existing workspace broker remains unchanged.

Staging acceptance: verify opt-in and opt-out discovery; run one resource batch and an approved named service inspection from the actual MCP client; compare to owner-side values, verify denied operation/unit and legacy workspace calls, and prove daemon remains non-root. Check resource visibility under deployed service isolation. No live runtime or systemd smoke is claimed by local tests.

## U3-B1: optional development service restart

No production/tunnel restart or package installation is delegated yet. The owner may opt in once for a small audited non-production service catalog. The original diagnostics-only configuration is unchanged. Add the boolean `restart_enabled: true` to the existing root-owned `host_diagnostics` section only after staging. A separate root-owned socket broker (based on the existing workspace broker's bounded framing, trusted JSON and peer UID pattern) isolates the privileged systemd operation from the non-root MCP daemon; no workspace process may reach its socket. No general sudo or agent-controlled privileged script. The broker accepts only exact approved running non-root units with names ending -dev.service, -stage.service or -test.service. Names alone do not prove safety: the owner must inspect actual unit identity, aliases, dependency/stop/restart propagation, all execution directives (including privileged prefixes), scripts, writable configuration and impact; never list a live/trading service or one coupled to the tunnel. The broker verifies canonical unit Id, User, active/load state and a nonzero InvocationID before try-restart. A different InvocationID and active state afterward are required for a ready receipt; this is not an application health check.

Example owner-only staging layout (illustrative defaults in the two `deploy/mcp-ssh-host-admin.*` units):
- Root-owned immutable reviewed release including schemas at /opt/mcp-ssh-host-admin/release, separate root-owned venv with reviewed pinned dependencies at /opt/mcp-ssh-host-admin/venv. All ancestors and dependencies must be root-owned and not group/world writable. Never run broker code from the MCP development checkout or its venv.
- /var/lib/mcp-ssh-host-admin and its receipts subdirectory root-owned 0755, approved.json root-owned 0644 containing a JSON list such as ["example-test.service"], broker.lock root-owned 0600 precreated. No private information in receipts. Configure and audit actual unit independently before starting the socket. The template assumes the existing mcpdev user/group. Owner verifies templates/config and enables only the socket, separately from the existing workspace broker. Do not install or activate on production before U4 gates.
- After staging, catalog returns restart_services from this one broker catalog. Diagnostic service_status permissions remain independent. The restart operation has no generic command permission and no user-supplied flags.

```json
{"version":"1.0","target":"host","request_id":"restart-001","action":"service_restart","payload":{"service":"example-test.service"}}
{"version":"1.0","target":"host","request_id":"poll-001","action":"restart_status","payload":{"operation_id":"restart-001"}}
```

Receipt is written and fsynced before acknowledgement (running/accepted, not success) and survives disconnect. Exact old request IDs are idempotent, mismatched service is conflict. Timeout, nonzero mutation exit or unverified changed invocation yields uncertain (systemd may still be operating); running/uncertain blocks ALL new restarts until an owner verifies actual state and reconciles the protected receipt, never automatic retry. Failed before mutation is distinct. Socket requests serialized, 256 receipt cap, no automatic eviction or replay of archived IDs; owner must stop and plan a retention migration when full. Read status using original operation ID, not the poll request ID. A missing/unavailable receipt after a transport error is not permission to issue another ID. This is a one-principal owner-authorized staging feature, not per-client approval for high-impact actions. The broker records no raw command output.

Acceptance: disposable non-root long-running test unit with no production dependencies; verify actual peer UID and socket not visible from workspace sandbox, initial/final InvocationIDs, real restart and application probe, no duplicate restart when client disconnects or retries same ID, deny unknown/root/production unit and mismatched ID, owner reconciliation after worker interruption, ordinary workspace calls remain unchanged. No actual root execution/systemd restart performed by development tests. Tunnel restart, package provisioning, journal and host file access remain separately gated; verify rollback/recovery before any self-restart.

## U3-B2: dependency preflight and journal metadata

Optional additions to root-owned host_diagnostics configuration (no duplication in workspace allowlists):

```json
"packages": ["gcc", "libpq-dev", "python3-venv"],
"journal_services": ["example-test.service"]
```

Omit either field (or use an empty list) to keep its actions undiscoverable. A package list enables package_status and package_plan; an exact-unit journal list enables journal_summary, independent of service_status and restart authorization. No new MCP tools or root broker privileges. Debian/Ubuntu-specific preflight; other systems report executable unavailable. Example requests:

```json
{"version":"1.0","target":"host","request_id":"dep-001","action":"package_status","payload":{"packages":["gcc","libpq-dev"]}}
{"version":"1.0","target":"host","request_id":"dep-002","action":"package_plan","payload":{"packages":["gcc","libpq-dev"]}}
{"version":"1.0","target":"host","request_id":"log-001","action":"journal_summary","payload":{"service":"example-test.service"}}
```

Maximum eight distinct exact approved package names per request, entire batch preauthorized. dpkg-query returns validated name/version/status; nonzero/missing/unreadable status is not proof of absence. apt-cache policy must identify the exact requested names and candidate versions. APT is always non-root, fixed simulate/no-remove/no-recommends, with local package lists only; no update, download, actual install, arbitrary flags, inherited configuration environment, shell or source modification. 15-second simulated solver and 3-second cache lookup per package, bounded capture, maximum 64 transaction rows. Parse only C-locale package transaction rows and reconcile install/upgrade/removal counts with summary; unknown output or removals fail closed. Return structured versions and action types with SHA256 of the reported plan, not raw output or package repository credentials. A digest fingerprints the reported simulation only (not a transaction lock, artifact digest, reproducible package set or installation authorization). Dependencies beyond the requested allowlist are visible for owner review, not automatically approved.

Journal summaries are non-root, exact explicitly approved service, current boot, last 20 accessible entries of priorities 0–4, five-second timeout. Return counts per priority and most recent timestamp (microseconds since Unix epoch); never return MESSAGE, cursor, environment, raw logs or stored credentials. No journal group membership or permission change. Zero visible entries may mean no matching messages OR inaccessible journal, not proof that service is healthy. Actual application troubleshooting may require owner-provided sanitized logs. No application health test.

Staging: validate real package status for known present/absent packages, dry-run against known staged local APT cache (including dependency/upgrade and failed resolution), compare report to owner-side simulation, and check a disposable service with synthetic warning records and credential-like message text. Verify non-root permissions, unavailable tools and denied targets. Local tests exercise actual schema and mocked subprocess outputs; the development container has no usable APT package index/installed package metadata and no visible journal entries, so successful real solver/journal evidence is pending.

System-wide installation is NOT implemented in this increment. APT maintainer scripts, dependency upgrades and service restarts can change unrelated workloads even for an allowed package. Do not pass the simulation digest to a generic privileged apt executor. Next: reviewed stage-only installation lifecycle using exact resolved package/artifact set, owner approval, independent maintenance and rollback gate; no production package or tunnel restart before actual isolated acceptance. Existing restart broker and all workspaces unchanged.
