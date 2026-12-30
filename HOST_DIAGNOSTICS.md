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
