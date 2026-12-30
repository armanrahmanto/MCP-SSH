# MCP-SSH v3 upgrade proposal — global allowlist, optional workspace context

Status: design only, 2026-12-30 WIB. No backend, host configuration, workspace, service or database changes. Owner direction: reduce terminal intervention; maintain project separation with independent environments; command allowlist global. This proposal explicitly revises the direction of the v2 architecture only after review. Existing deployment and security rules remain in effect until a reviewed release is activated.

## U0: verified compatibility baseline

Read AGENTS.md, ARCHITECTURE.md, README.md, PROJECT_STATE.md, WORKSPACE_ADMIN.md and CACHE.md. Actual MCP workspace/catalog reported the following owner-approved aliases; actual workspace/inspect succeeded for all five on 2026-12-30. Sizes are catalog allocations, not measured filesystem usage.

| ID | Base branch | Catalog MiB |
|---|---|---:|
| tradingsystem | develop | 1024 |
| forex-ea-lab | main | 1024 |
| mcp-memory-server | main | 1024 |
| mcp-backtest-server | main | 2048 |
| wanusada | main | 2048 |

Do not assume catalog includes every registered workspace (pilot or other legacy-only entries). Inventory the actual registry, mounts, ledger schema, runtime version and policy source during implementation before migration. Existing production release/config identity was not independently read in U0. WANUSADA's dedicated socket-only PostgreSQL dev service, peer mapping and persistent Cargo cache already have documented runtime acceptance; preserve those exactly, not the host main database. Existing MCP Memory project isolation remains independent.

## Architecture and invariants

MCP transport -> typed router -> authenticated principal -> global command policy -> execution context resolver -> existing sandbox/runner and bounded job/audit ledger.
A separate optional host administration interface uses a non-root host context with explicitly configured resources and a bounded typed broker for privileged actions. Do not turn the MCP daemon into root or expose arbitrary privileged shell. Existing workspace manager/broker remains available. One-time owner provisioning may be necessary; ordinary tasks should not require terminal use.

Three independent concepts:
- Global allowlist: server-approved executable classes/names and argument policy. Grant once for authorized principal and apply across approved workspace contexts; host-wide eligibility is NOT authority to every workspace or host resource. Existing Git publication policy remains separate.
- Workspace: stable project identity, optional context for generic execution, required for project-specific patch, Git, checkpoint and validate operations. Retain existing paths, ext4 allocations, source revision semantics, resource limits, caches, mounts, database mappings and remote authorizations.
- Environment: resolved per request/job, independent of command permissions. Default legacy environment unchanged; opt-in venv, Rust Cargo toolchain / cache and Node dependencies can be registered without granting new host access. venv is dependency isolation, not a filesystem security boundary. Existing bubblewrap/OS containment remains enforced for project jobs. No global mutable active workspace or environment activation.

## U1: global command policy and backwards-compatible configuration

Add a versioned global policy section to the root-owned host configuration. Define canonical executable identity/group, allowed contexts, risk class, and sensitive argument restrictions. Reuse existing command-policy implementation, curated approval flow, epoch/revocation, and whole-batch preflight; do not add a second authorization engine. Resolve known trusted toolchain executables rather than trusting PATH from project files. Interpreter/build tools may run arbitrary project code inside containment; do not treat name-only filtering as sufficient for host execution. Git read vs publication controls, database authorization and network restrictions remain independent.

Migration:
1. Read actual legacy policy, current static executable lists/groups, explicit restrictions and active grants (principal, workspace, base-policy fingerprint, epoch) without outputting secrets. Produce a dry-run report with the effective before/after matrix for every registered workspace and command; include added access, denied or unresolved entries, conflicts and old approvals.
2. Propose the union of eligible existing static commands as global *candidates*. Do not silently widen workspace-bound historical grants, transfer grants across principals, or revive expired/revoked entries. Owner approves the global policy once; legacy-only/unknown/sensitive commands remain restricted until reviewed. Native consent remains human-only; if elicitation unavailable, owner-approved configuration is the fallback, not a synthetic approval.
3. Maintain explicit legacy mode (default without new section). In global mode use the reviewed policy as single source of truth, with scope/OS resource restrictions still enforced; do not require duplicate per-workspace executable registration. Keep original static arrays and ledger records intact for rollback; avoid silently interpreting old grants as global. Report conflicts rather than merging them silently. New grants have explicit global scope and are bound to principal, policy version and approval epoch.
4. Activate atomically from validated config with backup, idle jobs, exact release identity and tested rollback. No auto-delete, force reset, mount recreation, repository reclone or cache copy. New workspace inherits global eligibility by default once registered and authorized; only environment/location/resource mapping is needed.

## U2: execution context and virtual environments

Preserve the eight public v1.0 tool names, action schemas, response envelopes, revision checks, request IDs, artifact paths and job/checkpoint semantics. Existing clients must continue using their current workspace_id requests unchanged. Maintain old request replay semantics; no reinterpretation of historical IDs.

Resolve workspace context per request and persist a minimal immutable job context identity plus policy/environment version at submission; recheck authorization before start, fail clearly on revoked access or changed runtime policy. Reject mismatched context on status/result/cancel; do not expose other projects' logs. Keep existing cwd/path validation and project lock/revision semantics. A job never changes another job's environment variables or process cwd.

Environment selection is opt-in, allowlisted metadata (no evaluation of arbitrary activation scripts): Python interpreter/venv, Rust toolchain and Cargo cache, Node runtime and package cache as needed. Use explicit executable resolution and per-child environment. No auto-creation of venv for all projects; reuse a compatible existing environment when explicitly configured. New environment data belongs in a bounded private runtime/cache area, separate from tracked source; avoid host-only absolute paths, symlink/hardlink escapes, stale environment relocation, and secret propagation. Existing cache paths /cache and /vendor and formal clean-validation behavior remain. Environment metadata/identity is separately recorded; source snapshot algorithm and existing revisions do not change. A dependency/runtime change may require revalidation even when source revision is unchanged. Avoid duplicate large dependencies; share immutable approved vendor/runtime components only when safe, keep writable cache/env private.

## U3: optional host context, not a fake workspace

Keep v1.0 workspace operations strict; never interpret missing workspace_id as system authority. Add an additive host tool or versioned generic execute contract (final schema selected after source audit). Generic host requests have explicit target=host, request_id, operation and optional context/cwd; no workspace required. Host auth/capabilities must be separately owner-enabled, default off. Existing v1.0 schema and tool count remain compatible for older clients; refresh only when opting into new capabilities. Separate host revision/preconditions for mutable configuration; never use a project hash for host changes.

Start with general non-root host diagnostics (status, disk, memory, processes, permitted logs), approved host file locations and approved non-root maintenance actions. Global command policy identifies eligible commands, and host context authorizes specific paths/resources; no arbitrary shell interpolation, hidden credentials, unrelated or live trading changes. For privileged operations (package/dependency provisioning, selected service start/restart, reviewed MCP deployment) extend the existing owner-installed broker with typed operations, fixed/approved targets and validated parameters; no generic sudo, arbitrary command/path, unrestricted network or shell. Broker audit, output redaction, timeout, bounded concurrency, lock and durable result; no credentials to workspace processes. High-impact actions require explicit owner consent. Preserve existing manual fallback and recovery channel; never restart the sole tunnel mid-job without durable reconnectable status and an approved rollback mechanism.

Host jobs reuse persistent job infrastructure with separate context ownership and artifact authorization, not a synthetic registered workspace or a global project switch. Keep ordinary workspace work operational while unrelated host diagnostics run; serialize service/config changes and sensitive package operations. Do not install a second AI or extra platform.

## U4: migration and acceptance

- U1 implement global policy resolver and dry-run importer; fixture with mixed legacy allowlists, grants/revocations and explicit denials. Test legacy compatibility, approved global reuse in two workspaces, unapproved/invalid command denial, principal restrictions and batch preflight. Verify no new permission before review; rollback to previous policy and server release.
- U2 implement environment resolver, then test simultaneous Python environments with conflicting package versions, unchanged v1.0 requests and source revisions, scoped cache/artifacts/checkpoints and independent cancellation. Verify WANUSADA existing Rust/cache/PG mapping and negative cross-workspace DB check without rebuilding unnecessarily.
- U3 implement host diagnostics first and typed admin operations in coherent increments. Test denied host permissions, path/argument restrictions, timeout and durable reconnect, authorized non-root diagnostics without workspace, and broker allow/deny for disposable fixtures. Service deployment changes only after separate review.
- U4 staging and activation: capture actual runtime, available disk/RAM, registered workspaces and idle jobs; back up config/release and durable state consistently, test migration on a copy, run existing full compatibility/regression suite once per coherent batch and focused tests. Side-by-side test before owner cutover using same tunnel configuration and credentials unchanged; retain legacy service fallback. Run actual connector inspect on all registered projects, representative harmless version/read checks, old job/artifact/checkpoint access where valid, approved global command across two workspace contexts, host diagnostic without workspace and environment separation. Compare manual interventions/tool calls/elapsed time and resources on a representative task; no efficiency claim before measured evidence. No automatic destructive cleanup, production trading changes or PostgreSQL reprovisioning.
- Acceptance: all legacy clients operate unchanged; new global approval usable across authorized workspaces; no cross-project environment/data exposure; no loss of jobs/checkpoints/artifacts; existing WANUSADA cache and development PostgreSQL still work; rollback tested; owner terminal intervention limited to initial activation, explicit sensitive actions or emergency recovery. Keep prior release and backup until actual acceptance.

Next action: source audit of configuration loader, allowlist/ledger, router, runner and broker; freeze new schema and build U1 as a coherent functional PR. Do not implement U2/U3 or change live configuration until U1 legacy tests pass. This document is a proposal; no tests of v3 functionality have been run.
