# U4 — staged migration, no automatic cutover

Status: v3 candidate backend is implemented through U3-B2. The live connector on 2026-12-30 still exposes the historical eight tools and old Git actions; no release ID is established by discovery alone. Actual catalog + workspace inspect succeeded for TradingSystem, Forex-EA-Lab, MCP Memory Server, MCP Backtest Server and WANUSADA. MCP Memory Server and WANUSADA reported dirty; preserve all local source and branch state. Catalog is not the full registry. U5 (Gemini/Google Drive collaboration) is deferred by the owner; no rclone, provider integration or new external services are needed.

## 1. Owner read-only inventory (while current connector is active)

From a separate reviewed exact-commit checkout, use system Python 3 (standard library only):

```sh
python3 scripts/v3_preflight.py /opt/mcp-ssh-v2-stage/mcp-tunnel.json
```

The config path is historical; use the actual active config if different, verify from owner-side deployment details without sharing credentials. The script requires a trusted root-owned config, defaults to the existing mcpdev identity (override --service-user only if the verified daemon uses another account), reports all registered workspace volume/capacity flags, cache/PG/environment presence, state capacity, job state counts, pending replay count and approval record count, and never prints absolute source paths, credentials, config content, request IDs or job results. The SQLite query uses read-only mode in one transaction; it does not instantiate the server or migrate schemas. SQLite may use normal read-only WAL shared-memory coordination. This is a point-in-time snapshot, not proof of quiescence. Shell exit 2 means owner review needed; no activation. A private state file, absent or unknown schema, unresolved jobs/pending operations, insufficient capacity, unmounted volume or path conflict must be reconciled before cutover. No automatic delete, retry, repair or ledger reset.

Optional candidate comparison:

```sh
python3 scripts/v3_preflight.py /path/to/current.json --candidate /path/to/proposed.json
```

This verifies structural preservation only: all existing top-level values and per-workspace values, registry identities, cache, PG, remote targets, validation profiles and approval epoch remain exactly equal; additive global policy/host diagnostics and new per-workspace environment sections are permitted, not authorized or semantically validated by this comparison. A changed or removed existing field requires separate review. The first phase should use the unchanged legacy config; enable v3 opt-ins later. Review the existing `python -m mcp_ssh CONFIG --preview-global-policy` separately, including each added command/context and old grant state; do not automatically apply its proposal. No broad global grants for host operations.

Owner must also verify actual current runtime SHA, service identity, service activation/drop-ins, independent rollback access (not MCP tunnel), system resource availability and idle workload. Report only sanitized facts, not raw service config or secrets. This preliminary inventory can be run without stopping the current tunnel.

## 2. Isolated stage — mandatory prior to existing connector cutover

- Use reviewed exact source/locked dependencies and non-root service identity. Stage code/release and state on separate paths; never point a parallel candidate process at live state, workspaces, cache, PostgreSQL socket or the same delegation subtree. JobService owns a persistent lock and migrates schema on startup.
- Use the existing isolated disposable fixtures or freshly owner-provisioned test volumes, separate state, separate delegated service/cgroup and STDIO; do not start a second connector with the same tunnel identity. Preserve existing workspace volumes; no reclone, hard reset or cleanup. Do not copy personal data or secrets into test fixtures.
- Run full Contracts and real delegated sandbox/timeout/cancellation gates, then legacy eight-tool discovery, old-format requests, Git review/commit evidence, persistent job/checkpoint/artifact read and restart on staged state. Exercise copied synthetic v2 ledger with prior completed request IDs; verify existing replay and interrupted-operation fence after candidate opens it, and old reader compatibility before considering rollback.
- On the stage only, enable reviewed global policy and host diagnostics. Verify authorized commands in two permitted test workspaces, denied unknown commands, exact same source revisions, private venvs and cross-project isolation. Use existing PostgreSQL fixture with no real resident or trading data, test old PG/cache mappings without reprovisioning. Test host resource status, package plan and warnings; opt-in restart broker only with an audited disposable non-root service and actual peer/namespace/disconnect/recovery gates. No live/tunnel restart or system-wide package installs. Skips and mocked tests are not acceptance.
- Benchmark the same representative coding task, record elapsed time, logical calls, payload size, resource evidence and interventions. Keep stage resource bounded; do not run heavy compilations or backtests concurrently on the small VPS.

## 3. Owner-reviewed maintenance window — only after stage gates

- Confirm exact reviewed release and actual old release; verify independent access and tested rollback. Stop new jobs/requests and allow active work to finish. Re-run preflight just before maintenance, reconcile unresolved operations, check no surviving step cgroups and verify any root brokers idle. Do not kill a build or trading process. Do not take a live-file copy of SQLite while writes may be occurring.
- After service is stopped by owner, preserve consistent private state, config, entrypoint/unit/launcher and release backup, including SQLite sidecars if present and artifact/checkpoint storage. Keep originals and mounts. Backup must be outside workspace and protected; check free space, verify restore on separate test state. Never expose credentials in an MCP response or repository. Use the existing deployment procedure for verified actual paths; do not assume the historical config or launcher remain current.
- Switch only reviewed backend release, initially unchanged config (eight-tool compatibility); one owner-managed restart and connector refresh. Do not recreate workspaces, postgres, cache, tunnel credentials, registry, grants or ledger. Run read-only connector discovery/inspect for every actual registered workspace; compare revision/HEAD and dirty state against maintenance baseline, including noncataloged entries. Verify pre-existing job/artifact/checkpoint lookups where valid. No mutations until legacy checks pass.
- Then, after reviewing the actual global-policy matrix, activate opt-ins in a separate reviewed step with config backup and refresh if needed. Verify approved command reuse across two contexts, existing WANUSADA dev PostgreSQL/cache, host diagnostics and Git additions. Service restart broker deployment is optional and separate. The production connector remains legacy-compatible; do not promise actual elapsed/CPU savings without measurements.

## 4. Rollback

If startup/connector or any acceptance gate fails, keep endpoint offline for new mutations, use independent owner access, restore previous reviewed release/config/entrypoint and verify exact previous service behavior. Do not restore stale database or overwrite workspace files. If candidate has opened state, old-reader compatibility must have been verified at stage. If a candidate has accepted work or state is uncertain, reconcile all operations before rollback; do not blindly restore an earlier state snapshot (would discard results and could replay a mutation). A protected consistent backup is for verified recovery, not normal rewind. Confirm legacy discovery and all workspace access again. Keep rollback release/backup until owner accepts U4.

U4 acceptance is not claimed until actual owner-side stage and connector cutover evidence exist. Host mutation, full package provisioning and MCP self-restart remain separate gates. U5 deferred.

## U4-B evidence and next gate (2026-12-30)

Owner ran reviewed 2ce4d84 preflight against actual current config: seven registered volumes all pass, state free 204 MiB, no queued/running/interrupted jobs (10 failed, 10 succeeded), 368 replay requests, three pending, three approvals. Live seven workspace inspections succeeded (MCP-SSH, MCP Memory and WANUSADA dirty; pilot HEAD unknown); preserve all. Pending IDs were reviewed privately but exact historical outcomes not proven; retain original pending rows and fail-closed replay fences, no fabricated success, delete, retry or automatic resolution. Final cutover still requires owner acceptance of unresolved historical receipts and idle state verification; isolated stage can proceed regardless.

Owner actual real runtime and security gates on exact 2ce4d84 both PASS: 4 sandbox tests, inspect/failed-validation rollback/successful patch+evidence, namespace identity, cross-process execution lock, CPU/PID/memory enforcement, descendant cleanup and physical workspace bound. Runtime 3.491s, CPU 2.827s, peak 72.8M, swap 0; security 3.155s, CPU 1.944s, peak 75.1M, swap 0. These are fixture service statistics, not measured v3 production resource savings.

Next owner-only gate: `bash scripts/provision_v3_gate.sh REVIEWED_RELEASE mcpdev /home/mcpdev/.venv/bin/python3`. Creates five dedicated temporary tmpfs mounts (128 MiB each, allocated on demand) and a transient delegated service. Synthetic v2 schema with reserved pending ID and old approval record, actual STDIO legacy and global configuration restart on same synthetic state, old complete response replay, pending fence, artifact/checkpoint/job retrieval, same command in two distinct actual root-owned offline venvs, denied shell, local Git refs, optional host resource and exact transient unit status, then legacy configuration again. Verifies source revision and pending/approval rows preserved. No live state read/write, no real project data or broker installation, no package downloads, no real service restart or external Git. Uses system Python venv without pip; if absent, stop, do not install automatically. Returns to legacy CONFIGURATION on v3 binary, not proof of old binary rollback. Local syntax, compile and synthetic SQLite schema test passed; real script needs owner-run stage evidence, not claimed complete.

## U4-C compatibility acceptance and actual previous-runtime rollback gate

The exact merged 5f832d1 compatibility fixture passed on VPS (7.702s wall, 7.128s CPU, 101.3M memory peak, no swap). All six reported checks passed. No live state changed.

For the remaining rollback evidence, use the same fixture with a fourth argument, a distinct owner-reviewed root-owned previous source directory with the actual V2 package:

```sh
bash scripts/provision_v3_gate.sh REVIEWED_V3 mcpdev /home/mcpdev/.venv/bin/python3 REVIEWED_V2
```

Verify the previous source actually corresponds to the active service before treating this as rollback evidence; its historical directory is /opt/mcp-ssh-v2-stage, not a guarantee. Use a known exact release or trusted installed source; do not use a writable development checkout. The first and final sessions run the previous package in its own working directory; the middle runs the reviewed V3 package against the same synthetic state. Verify old receipt replay, unresolved fence, fresh execution, artifact/checkpoint lookup, old and candidate job lookup and a new V2 job. No production state/configuration, service restart, package installation or live rollback; no automatic cutover. The old-source runtime evidence, owner acknowledgement of historical unresolved requests, verified independent recovery access and final quiescence/backup remain required. This optional gate does not repeat the already completed runtime/security wrappers.

## U4-D actual rollback evidence and first cutover

Owner verified installed V2 marker c4a1ce6 and identical deployed source against exact clean V2 checkout (ignoring bytecode). Owner's actual fa1dec4 rollback test passed V2->V3->V2, candidate job retrieval, fresh old execute/job, preserved pending fence/source/SQL rows (8.199s, CPU 7.503s, memory peak 95.4M, zero swap). Owner accepted retaining the three unresolved historical receipts as fenced, without replay or invented outcomes.

First activation: owner-only `python3 -B -m scripts.v3_cutover CANDIDATE PREVIOUS CANDIDATE_SHA PREVIOUS_SHA --retain-pending WORKSPACE ID ... --apply` from the exact approved candidate checkout. The owner must pause MCP-SSH calls in all projects, ensure independent recovery terminal, no running jobs or provisioning and explicitly pass only reviewed pending pairs. This procedure is intentionally specific to the current historical installed path and launcher; it fails if identity, source, paths, config, capacity, pending set or step/broker state differs. It stops only mcp-tunnel.service, creates root-private backup and verifies a separate restored copy, changes only installed mcp_ssh package and revision marker, starts service with identical configuration. It does not update the workspace manager, brokers, tunnel credentials, workspaces, PostgreSQL, cache, ledger or approvals. Retain backup and previous package directory reported by the script. Failure before new service start restores old package and restarts old service when stopped. Once candidate start attempted, stop accepting new work and reconcile receipts/jobs before any rollback; use protected previous package/marker and unchanged config, never rewind live state. Actual connector discovery/inspection and old job/checkpoint checks must pass before any opt-in activation. Local tests cover read-only exact pending/job gate and source comparison, not actual service shutdown/backup/swap on this host; owner execution is required.
