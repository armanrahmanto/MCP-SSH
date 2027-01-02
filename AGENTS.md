# Agent operating rules

## Primary objective
Optimize coding execution with Instant effort: fewer tool calls, less context, reliable results and low VPS overhead. Build a minimum usable MCP-SSH, not an enterprise platform. No extra LLM, Codex or Cloud Work dependency. Preserve approved architecture and existing correct behavior.

## Scope and priorities
Read ARCHITECTURE.md and PROJECT_STATE.md before work. The current priority is execution efficiency. Finish essential batch execution checks, then implement workspace inspection and multi-file reads/search, atomic multi-file edits with compile/test, and reviewed Git publication. Reuse existing MCP Memory rather than duplicating it. Keep persistent jobs minimal and defer optional recovery interfaces, elaborate indexing, extra abstractions and speculative features unless a demonstrated blocker requires them.
Use the simplest adequate implementation. Prefer ordinary bounded search over a new index/database until measured need. Evaluate expensive full-workspace hashing and resource configuration against actual workloads; do not weaken isolation or stale-write protection merely to improve speed. Do not expand scope or rewrite working components without a concrete reason. Record deferred items in the existing checkpoint, not a new subsystem.

Post-cutover owner priority: reliable GitHub integration, workspace onboarding/sync and persistent per-project authorization. Finish these practical workflows and deployment evidence before adding new execution, Memory or security subsystems. Prefer existing GitHub connector for PR/CI/merge. Use one-time owner approval of repo and sync permissions, no unrestricted credential/network/root access.

## Execution and testing
Group related changes into one coherent functional PR; avoid micro-PRs, repetitive audits and documentation for every submodule. Batch independent tool operations and keep outputs concise. Use Instant where practical; escalate only when necessary. Continue within available authority and context without asking the owner to approve routine steps.
Test actual success, failure/timeout, workspace isolation, stale or unintended edits, and truthful compile/test/Git results. Prefer representative end-to-end tests plus targeted regression tests for concrete risks. Do not multiply tests for speculative edge cases. Preserve existing useful tests and required safety gates; skipped runtime tests are not evidence of runtime success. If a prerequisite is unavailable, record the blocker and continue independent useful work rather than repeatedly auditing it.
Only benchmark or profile with explicit owner approval. When approved, measure legacy versus v2 on the same coding task: tool calls, response bytes, completion, manual intervention, elapsed time and VPS resources. Three calls is an illustrative target, not a reason to bypass review. No efficiency claims without measurements.

## Continuity and authority
Update PROJECT_STATE.md with verified results, blockers and next action after each coherent unit. If context becomes inconsistent, stop edits and prepare handoff. Owner authorizes agent to merge its own MCP-SSH changes without manual owner intervention. Use branch/PR, review actual diff and required CI/test results, merge only verified head; never bypass protections. Documentation-only baseline may merge after content review if no CI exists. Authorization is scoped to this repository, not other repositories or live services.

## Non-negotiable safety
Never publish secrets, VPS private configuration, credentials or unsanitized source. No root escalation, live trading/exchange changes, unrelated service changes or destructive git operations. Maintain non-root execution, workspace authorization and isolation, bounded execution, truthful failure reporting and explicit reviewed publication. Production deployment only after M11 gates. Report blockers and unverified claims explicitly.

## Development workflow efficiency
Use one local working tree as the active source. Use available conversation context first; use MCP Memory handoff on session change or insufficient context, update it at session end, GitHub fallback only if unavailable. Do not continuously reconcile the three systems. Use git/development_status for lightweight local metadata; request detail only for review. Use owner-defined default validation profile, reuse exact valid receipts, and use finalize for reviewed publication preparation. Reconcile against the approved integration commit only at integration boundaries; never discard nonidentical local files or staged changes.

### Tree-based development review
Use compact development status and finalize for routine work. Use git review with format=manifest for whole-tree metadata and review identity; request paths only for files requiring textual diff. Do not request the full diff just for commit, validation or reconciliation. A manifest review binds the complete tree, not only selected paths. Preserve validation and revision guards. If publication is blocked, resolve the reported condition; do not bypass redaction or authorization. Existing explicit diff review remains available.
