# MCP-SSH v3 upgrade proposal — global allowlist, optional workspace context

Status: U1 and U2 Python environment/context merged; U2-G Git workflow candidate; U3–U5 remain planned, 2026-12-30 WIB. No live host configuration, workspace, service or database changes. Owner direction: reduce terminal intervention; maintain project separation with independent environments; command allowlist global. This proposal explicitly revises the direction of the v2 architecture only after review. Existing deployment and security rules remain in effect until a reviewed release is activated.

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

U2 candidate implements opt-in Python profile using fixed, immutable owner-provisioned private venv, per-child command mapping, context-keyed validation evidence and durable job-context preflight. Existing Rust/Node cache isolation is preserved; alternate Rust/Node toolchain selection is deferred. See WORKSPACE_ADMIN.md and PROJECT_STATE.md for limitations and staging gates.

## U2-G: Git workflow expansion

Additive v1.0 actions: trusted approved-base fetch without checkout (fixed local refs/mcp/approved-base and exact remote SHA), branch from exact local commit, clean local fast-forward merge, local non-overwriting lightweight tag and bounded refs listing. Existing review artifact paging, authorized one-reviewed-commit publication and connector PR workflow remain unchanged. Divergent merge, stash/pop, submodule network updates, arbitrary remote refs and multi-commit direct publication are deferred; see WORKSPACE_ADMIN.md and PROJECT_STATE.md. No live changes.

## U3: optional host context, not a fake workspace

Keep v1.0 workspace operations strict; never interpret missing workspace_id as system authority. Add an additive host tool or versioned generic execute contract (final schema selected after source audit). Generic host requests have explicit target=host, request_id, operation and optional context/cwd; no workspace required. Host auth/capabilities must be separately owner-enabled, default off. Existing v1.0 schema and tool count remain compatible for older clients; refresh only when opting into new capabilities. Separate host revision/preconditions for mutable configuration; never use a project hash for host changes.

Start with general non-root host diagnostics (status, disk, memory, processes, permitted logs), approved host file locations and approved non-root maintenance actions. Global command policy identifies eligible commands, and host context authorizes specific paths/resources; no arbitrary shell interpolation, hidden credentials, unrelated or live trading changes. For privileged operations (package/dependency provisioning, selected service start/restart, reviewed MCP deployment) extend the existing owner-installed broker with typed operations, fixed/approved targets and validated parameters; no generic sudo, arbitrary command/path, unrestricted network or shell. Broker audit, output redaction, timeout, bounded concurrency, lock and durable result; no credentials to workspace processes. High-impact actions require explicit owner consent. Preserve existing manual fallback and recovery channel; never restart the sole tunnel mid-job without durable reconnectable status and an approved rollback mechanism.

Host jobs reuse persistent job infrastructure with separate context ownership and artifact authorization, not a synthetic registered workspace or a global project switch. Keep ordinary workspace work operational while unrelated host diagnostics run; serialize service/config changes and sensitive package operations. Do not install a second AI or extra platform.

U3-A candidate adds a separate optional read-only host tool: owner-approved operation/unit catalog, batched resource diagnostics and exact named service properties. See HOST_DIAGNOSTICS.md. Existing eight contracts unchanged by default; restart, package provisioning, raw logs and host mutations remain U3-B, not implemented or activated.

U3-B1 candidate adds optional controlled development service restart with durable request-ID receipts and owner-approved exact targets. See HOST_DIAGNOSTICS.md. Live/tunnel restart, dependency provisioning and raw journal/file access remain separately gated; no deployment.

U3-B2 candidate adds owner-scoped non-root package status, APT dry-run plans and journal warning metadata. No package install or raw journal access, no new broker privileges. See HOST_DIAGNOSTICS.md; successful actual stage probes and owner-approved installation/rollback remain separate gates. U5 can use existing Git connector without live package installation.

## U4: migration and acceptance

U4-A preparation: owner-side read-only inventory, strict additive candidate compatibility check and staged migration/rollback procedure in V3_MIGRATION.md. Actual staging and cutover still pending.

- U1 implement global policy resolver and dry-run importer; fixture with mixed legacy allowlists, grants/revocations and explicit denials. Test legacy compatibility, approved global reuse in two workspaces, unapproved/invalid command denial, principal restrictions and batch preflight. Verify no new permission before review; rollback to previous policy and server release.
- U2 implement environment resolver, then test simultaneous Python environments with conflicting package versions, unchanged v1.0 requests and source revisions, scoped cache/artifacts/checkpoints and independent cancellation. Verify WANUSADA existing Rust/cache/PG mapping and negative cross-workspace DB check without rebuilding unnecessarily.
- U3 implement host diagnostics first and typed admin operations in coherent increments. Test denied host permissions, path/argument restrictions, timeout and durable reconnect, authorized non-root diagnostics without workspace, and broker allow/deny for disposable fixtures. Service deployment changes only after separate review.
- U4 staging and activation: capture actual runtime, available disk/RAM, registered workspaces and idle jobs; back up config/release and durable state consistently, test migration on a copy, run existing full compatibility/regression suite once per coherent batch and focused tests. Side-by-side test before owner cutover using same tunnel configuration and credentials unchanged; retain legacy service fallback. Run actual connector inspect on all registered projects, representative harmless version/read checks, old job/artifact/checkpoint access where valid, approved global command across two workspace contexts, host diagnostic without workspace and environment separation. Compare manual interventions/tool calls/elapsed time and resources on a representative task; no efficiency claim before measured evidence. No automatic destructive cleanup, production trading changes or PostgreSQL reprovisioning.
- Acceptance: all legacy clients operate unchanged; new global approval usable across authorized workspaces; no cross-project environment/data exposure; no loss of jobs/checkpoints/artifacts; existing WANUSADA cache and development PostgreSQL still work; rollback tested; owner terminal intervention limited to initial activation, explicit sensitive actions or emergency recovery. Keep prior release and backup until actual acceptance.

U1 implementation candidate: see WORKSPACE_ADMIN.md and PROJECT_STATE.md for configuration, local compatibility tests, and remaining gates. Retain per-workspace Git authorization (global allowlist excludes git until U2-G); global static policy is used for execute and formal validation, while interactive approval is execute-only. Do not change live configuration until reviewed rollout.

## U5: External Agent Collaboration (deferred by owner, 2026-12-30 WIB)

Owner postponed this milestone due to Gemini quota limitations. Preserve the design only; do not implement, configure or connect Drive/rclone/Gemini unless owner reactivates U5. Focus on U4 and remaining host administration gates.

Goal: MCP-SSH coordinates parallel development with external AI agents (initially ChatGPT and Gemini), without requiring those agents to hold SSH/GitHub credentials, run MCP, or access the VPS directly. GitHub remains the canonical source; Google Drive is an exchange channel, not the repository. Pilot WANUSADA: ChatGPT owns financial/Siskeudes modules; Gemini owns population modules. The owner decides requirements and shared-module ownership; ChatGPT integrates reviewed changes and publishes PRs under the existing repository policy. Generic feature, disabled by default, with no requirement for new LLM infrastructure or MCP-Gateway.

### Minimal transport and state
Use a locally installed, owner-configured rclone Google Drive remote with an approved dedicated folder ID/path and minimum access. Verify the selected Gemini workflow can actually read/write ordinary source file artifacts (not merely Google Docs or chat output), including nested paths, before promising unattended collaboration. If direct writes are unavailable, use a manual submission to the same inbox initially; do not build an alternative AI service. Avoid new subscriptions and persistent watchers during the pilot. Invoke explicit pull/publish or a small optional scheduled sync only after correctness and resource checks.

Per opted-in workspace, configure an exchange root outside source, bounded storage, remote folder and approved export paths. Use directional copy (not destructive mirror or unrestricted bidirectional sync), per-task immutable exports, submission downloads into quarantine, and atomic local promotion of verified snapshots; no writes through a Drive mount into a Git worktree. Do not copy .git, target, .venv, node_modules, credentials, logs, real resident data, database dumps, production configuration or unrelated repositories. Export approved tracked source and necessary sanitized context only. No external agent may modify MCP configuration, command policy, authorization, deployment scripts through an import, or treat supplied instructions as permission. Credentials stay with the transport adapter, not workspace code or external agents.

Example exchange per workspace:
- context/ — approved architecture, contract, coding rules, sanitized schema and synthetic test fixtures; versioned by task/base commit.
- tasks/<task-id>/ — assigned scope, accepted shared API/database contracts, base branch and exact Git SHA, task state and acceptance criteria, approved source snapshot.
- submissions/<task-id>/<submission-id>/ — proposed text files or patch, manifest (relative paths, add/modify/delete, task/base SHA, author label, completion marker).
- reviews/<task-id>/ — sanitized diff summary, validation results, requested revisions and PR reference.
- completed/ — immutable receipt/reference, not another complete source repository.

Task records are authoritative locally; external author labels are informational, not authentication. A submission completion marker is a hint, not trust. Require complete stable snapshot, path and size validation, collision/case checks, no symlink or traversal, verify actual bytes and record local SHA256 manifest/content digest; reject incomplete, changed or duplicate identifiers and unknown base SHA. Restrict modifications/deletions to assigned paths; flag changes to shared code, migrations outside reservations and security-sensitive files for integrator review. Never auto-execute submitted scripts or trust submitted test logs. Import into a disposable branch/worktree or existing isolated development context with exact base, preserve active workspace edits, use existing patch/revision and review mechanisms, and reject or rebase explicitly on conflicting/stale changes. A separate worktree is not required if existing clean isolated checkout can safely support the import. Keep workspace and environment isolation intact.

### Proposed collaboration capabilities
Final schema follows source audit; existing eight v1.0 tools remain unchanged, and the feature is opt-in.
- task/list, task/create: issue scoped task with base SHA, ownership/allowed paths, migration reservation and acceptance criteria.
- export: publish approved source/context to a per-task folder; return task ID and evidence.
- sync/status: pull only eligible submissions, report pending/ready/invalid/conflict, transport health and job state.
- review/import: inspect actual proposed changes in quarantine, validate against base and assigned scope, import reviewed content into a named integration branch without overwriting dirty work.
- feedback: publish bounded sanitized findings and request revisions; complete with verified GitHub PR link and commit receipt.

Reuse existing job/artifact/checkpoint infrastructure, request IDs, locks, redaction, bounded logs and existing Git review/publication workflow (GitHub connector initially). Do not create a second queue, database, Git server or agent scheduler. Absence of submissions is a valid result. Retry only known safe transfer operations; interrupted import follows existing fail-closed reconciliation. Integration branch names and task identifiers must be collision-resistant; never trust user-defined remote paths or remote shell commands. Git publication is separately reviewed and authorized, never triggered merely by file sync.

### WANUSADA coordination and acceptance
Partition domains by task paths; both agents use the same versioned architecture and contracts for Axum routes, SQLx/PostgreSQL, Askama UI, permissions, schema names and references. Reserve migration filenames/sequence centrally before export; integrator owns shared router/schema/authorization and resolves dependencies. Use synthetic population fixtures only; no live resident data or county access. Shared-file edits require explicit coordination rather than last-writer-wins. Pilot with one small independent population task while financial work continues; test sanitized export, actual Gemini submission or documented manual fallback, non-destructive pull, duplicate/stale/conflicting/invalid submission rejection, review/import, representative existing test, PR creation and feedback. Run negative tests for forbidden paths and cross-project isolation. Restart/retry must preserve task identity. Compare manual interventions, transfer volume, elapsed time and resource use; no speed or cost claim until measured. Pilot acceptance requires existing WANUSADA workspace/cache/PostgreSQL untouched by transport and no data or credentials disclosed.

U5 depends on U1 global-policy groundwork and U2 context handling; Git workflow expansion (U2-G: standard safe local branch/fetch/merge/stash/tag/submodule where authorized, bounded paged review, per-repository reviewed remote publication) is related but direct remote push is not a prerequisite. Start collaboration with GitHub connector PRs and existing Git controls rather than waiting for all host administration features. U5 can run in parallel with subsequent host work once the required isolation and review contracts are ready. No provider account connection, sync, installation, permission or runtime change in this design update.
