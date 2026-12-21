# MCP-SSH v2 — design baseline 1.0
Approved direction: optimize coding with Instant effort through deterministic server-side execution, not model changes. No additional LLM, Codex or Cloud Work dependency. Universal project support; MCP Memory remains separate.
## Architecture
MCP transport -> typed tool router -> authorization and workspace registry -> execution/inspection/patch/git/job services -> bounded result envelope and audit ledger. Use existing transport where compatible; implementation language and dependencies finalized after M0 audit. Keep legacy endpoint available through migration.
## Tool contracts
All mutations require workspace ID, request ID (idempotency key), expected revision where applicable. Responses: status, request ID, revision, concise summary, diagnostics, artifact handles, truncation flag and next action. Explicit errors, never report success on partial failure.
- workspace: register/clone approved repositories, inspect status, load project rules, report revision.
- inspect: multi-file ranges, symbol/reference search, dependency hints; bounded output and pagination, no silent omission.
- patch: unified diff or structured edits, expected file hashes, dry run, atomic transaction, optional validation pipeline; reject stale edits; rollback only transaction-owned changes.
- execute: ordered argv steps, per-step timeout, fail-fast by default, bounded stdout/stderr; no shell interpolation by default.
- validate: configured compile/lint/test pipelines, machine-readable failures and full log handles.
- git: status/diff/branch/commit/push; explicit publish action, expected head, no force push, no implicit merge outside authorized policy. Status is available for every authorized Git workspace, independent of remote credentials. Sync uses an owner-configured repo/base branch, exact GitHub head, clean worktree, and fast-forward only; network fetch uses disposable trusted bare state, importing the verified bundle within the existing sandbox. Registration can grant persistent pull-only permission using the existing GitHub identity; PR/CI/merge stay with GitHub connector and direct publication remains separately authorized.
- job: start/status/result/cancel for long-running tasks; durable state, process group cancellation, bounded concurrency.
- checkpoint: persist task progress, revision, evidence and next step; optional MCP Memory integration with explicit project identity and failure reporting.
## Workflow
Inspect workspace and AGENTS -> patch and validate -> review diff and publish. Aim for three calls on routine small changes, not a hard cap. Never skip verification to meet target. Batch independent operations; server handles deterministic loops. Return relevant excerpts and diagnostics rather than entire logs; configurable byte limits and continuation handles.
## Security and reliability
Non-root dedicated identity; per-project authorization; canonical path containment including symlink and traversal checks; isolate workspaces and concurrent writers; command policy and OS-level sandbox/resource limits; no unrestricted shell or secret access. Redact credentials from outputs, logs and public repo. Do not touch live trading/exchange or unrelated services. Restrict network and credentials by workspace. Test malicious paths, command arguments, races, timeout, cancellation, restart recovery and replay. Never expose deployment secrets. Keep existing MCP service intact until validated side-by-side deployment and rollback plan.
## Milestones and gates
M0 audit deployed source, tools, permissions, transport, resource baseline (read-only; sanitize before publishing).
M1 freeze versioned schemas, threat model and compatibility tests.
M2 batch execution with fail-fast, timeout and resource tests.
M3 smart context/indexing with accuracy and output limits.
M4 atomic patch with stale revision, rollback and concurrency tests.
M5 compiler/test pipeline with real exit status and diagnostic extraction.
M6 git workflow with authorization and expected-head tests.
M7 persistent jobs with cancellation/restart tests.
M8 MCP Memory integration with isolation and failure recovery.
M9 security audit and regression suite.
M10 benchmark legacy vs v2 on identical coding tasks: calls, bytes, completion rate, manual intervention, time, VPS CPU/RAM; target 12 to 3 calls for illustrative routine task, not measured or guaranteed.
M11 side-by-side deployment, smoke tests, migration and rollback; no production replacement before gates pass.
Each milestone requires tests, evidence, checkpoint and review before merge. No claim of measured improvement until benchmark.


### Owner-approved workspace onboarding
An optional owner-installed local systemd socket accepts only an approved workspace alias and request ID from the existing mcpdev identity. The root-owned catalog fixes GitHub repository, base branch and disk size; the broker invokes only the existing Workspace Manager's ensure operation, with no caller-supplied command, credentials, path or flags. The MCP server stays non-root and sandbox jobs do not receive the host socket. The owner tool remains responsible for mount/config validation and rollback. Provisioning acknowledges a durable per-alias status before it can restart the tunnel; catalog/status are read-only and reconnect-safe. A running record left after interruption requires owner reconciliation, not automatic replay. Direct push, removal, approval changes and deployment are not delegated.

### Interactive execute allowlist
An owner-enabled trusted MCP client may request persistent permission for an exact installed coding command via execute/authorize. The native MCP elicitation response, not a request-field boolean, is required. Grants are scoped to principal, workspace, base policy and owner-controlled approval epoch, stored in the existing private ledger, and used only by execute (including its job path). Run still preflights the entire batch; a denied command cannot run any steps. Approval does not install software or grant host access, network, Git mutation or unrestricted command classes. The OS sandbox and all argument restrictions remain active. The owner must verify that the client presents approval to a human and does not auto-answer; feature is disabled by default.

### Local Git review and connector handoff
Local review defaults to HEAD for pull-only/unconfigured workspaces; an explicit locally available ancestor base SHA from the GitHub connector supports reviewing the full feature diff without remote credentials. A temporary index and object store inside the existing sandbox include new nonignored files without changing the working index or refs. Bounded complete diff is digest-checked after capture and redaction; binary, redacted or oversized changes fail explicitly. Commit checks the reviewed staged diff and validation evidence, then verifies committed changes and clean worktree. Existing clean branches can be switched without force or ignored-file overwrite. Use a local feature branch for commit, publish equivalent reviewed content through GitHub connector, then switch to the original base branch and sync its new verified remote head. Local and connector commit SHAs may differ; do not reset or force-update either branch.
