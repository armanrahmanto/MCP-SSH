# MCP-SSH v2

**Give your AI a real development environment — not an unrestricted shell.**

MCP-SSH is a Model Context Protocol (MCP) server designed for efficient, controlled AI-assisted software development on a remote Linux machine. It lets an MCP-compatible AI inspect, edit, build, test and review code in persistent, owner-approved workspaces.

Its goal is simple: let the model concentrate on reasoning while the server handles deterministic coding operations. No additional LLM, Codex service or cloud coding agent is required.

## Why MCP-SSH?

Conventional remote coding tools often require a separate interaction for every file read, write, command and test. This creates unnecessary round trips and makes it difficult to maintain consistent project state across conversations.

MCP-SSH combines related operations, returns bounded evidence and preserves the development environment between sessions. It is particularly useful for lightweight or fast-response AI modes, where minimizing unnecessary interactions matters.

- Work on real repositories rather than temporary chat-generated snippets.
- Reuse installed compilers, interpreters and project dependencies.
- Read multiple files and search relevant code without dumping an entire repository into context.
- Apply structured changes with stale-write protection and optional transactional validation.
- Keep multiple projects isolated and explicitly authorized.
- Review changes before publishing them through GitHub.
- Resume work using persistent checkpoints and optional external project memory.

## How it works

```mermaid
flowchart TD
    A[AI / MCP client] --> B[MCP transport]
    B --> C[Typed router and authorization]
    C --> D[Workspace registry]
    D --> E[Inspection and structured editing]
    D --> F[Execution and validation]
    D --> G[Git and persistent jobs]
    E --> H[Bounded results and evidence]
    F --> H
    G --> H
    H --> A
    A -. Optional project memory .-> I[MCP Memory Server]
    A --> J[GitHub connector]
```

The server runs under a dedicated non-root identity. The owner controls repository access, command policy, resource limits and deployment. Each request is associated with an authorized workspace; the AI does not receive unrestricted host administration privileges.

## Eight focused tools

| Tool | Purpose |
| --- | --- |
| workspace | Inspect workspace context and revision; discover and provision owner-approved projects where configured. |
| inspect | Read file ranges, search code and retrieve bounded output or stored artifacts. |
| patch | Apply structured multi-file edits with revision checks and optional validation/rollback. |
| execute | Run ordered, policy-approved argument-vector commands with timeouts and bounded output. |
| validate | Run configured build, lint or test profiles and return actual exit status and evidence. |
| git | Inspect repository status, review changes, manage local branches and commits, and perform authorized fast-forward synchronization. |
| job | Manage longer-running work through persistent job state, status, results and cancellation. |
| checkpoint | Preserve progress, revision, evidence and next actions for later sessions. |

See [protocol schemas](schemas/protocol.json) for exact request contracts. The current editing interface uses structured edits; unified diff input is not supported by the deployed implementation.

## A typical coding session

1. Inspect the approved workspace, project instructions and current revision.
2. Read relevant source files and search for affected symbols.
3. Apply a structured patch and run the appropriate validation profile.
4. Review the actual changes and test evidence.
5. Commit locally and publish reviewed changes using the GitHub connector.
6. Save a checkpoint so the next session can resume without reconstructing the entire task.

Independent operations can be grouped. Three coding calls are an illustrative target for small tasks, not a limit or a reason to skip review.

### Example request

The following is a protocol envelope for the workspace tool, not a shell command:

```json
{
  "version": "1.0",
  "workspace_id": "my-project",
  "request_id": "inspect-001",
  "action": "inspect",
  "payload": {}
}
```

Use an actual approved workspace alias and a fresh request ID. Follow the action-specific schema for mutation requests, including the expected revision where required. Inspect responses provide context and revision information for subsequent operations.

## Persistent, isolated workspaces

A workspace is a dedicated development checkout with its own authorization and bounded storage. It survives chat sessions and allows the AI to continue working on real project files.

The optional Workspace Manager supports owner-side onboarding, status, synchronization and access revocation. An optional local administration broker lets an AI request provisioning of aliases that the owner has already approved. It cannot select arbitrary repositories, commands or host paths.

For example, an owner can define a catalog:

```json
{
  "my-project": {
    "repo": "OWNER/REPOSITORY",
    "branch": "main",
    "size": 1024
  }
}
```

The size is in MiB. Private repositories require existing authorized Git access. Provisioning can briefly restart the MCP tunnel; clients should reconnect and check status rather than resubmit the same operation blindly.

## Reliable editing and validation

MCP-SSH is designed to avoid common remote coding failures:

- Revision and file preconditions reject stale changes.
- Structured edits can be grouped into a transaction.
- Validation failure can roll back transaction-owned changes when validation is part of that transaction.
- Output includes real diagnostics, exit status and artifact references.
- Bounded previews indicate truncation instead of silently omitting results.
- Interrupted or uncertain mutations fail closed and require reconciliation rather than automatic replay.

Validation depends on installed project dependencies and configured profiles. Passing a test is not a guarantee of production correctness.

## GitHub integration

MCP-SSH separates local development from remote publication. The recommended workflow uses the GitHub connector for remote branches, commits, pull requests, CI and merge.

On an approved clean base branch, synchronize against the exact GitHub head, create a local feature branch, edit and validate, then review the complete bounded text diff. The review includes new nonignored files. Publish equivalent reviewed changes through the connector, verify the remote diff and CI, then merge under the repository's policy.

After merge, switch back to the local base branch and synchronize its verified remote head. Local and connector commit SHAs may differ. Do not force-reset a divergent branch.

Pull-only repository authorization does not grant push access. Binary, oversized or redacted review content is rejected explicitly rather than silently published.

## Security by design

MCP-SSH is not intended to be a general-purpose remote administration interface.

| Control | Purpose |
| --- | --- |
| Non-root execution | Keep coding operations separate from host administration. |
| Workspace authorization | Restrict access to explicitly approved projects. |
| Path containment | Prevent traversal and symlink escapes. |
| Command policy | Restrict executable classes and arguments. |
| OS sandbox and resource limits | Bound CPU, memory, processes and workspace storage in supported deployments. |
| Revision and replay checks | Prevent stale or uncertain mutations from being silently repeated. |
| Output redaction | Reduce accidental exposure of credentials in returned logs. |
| Explicit Git review | Keep publication separate from ordinary editing. |

The optional interactive command approval mechanism is disabled by default. Enable it only after verifying that the MCP client presents genuine human consent. It grants eligible executable names within the scoped execute policy, not root, unrestricted shell, network or Git mutation access.

These controls reduce risk but do not eliminate it. Use a dedicated development host, reviewed releases, least-privilege credentials and backups. Do not expose live trading systems or unrelated production services to development workspaces.

## Getting started

MCP-SSH targets a Linux development host. The verified deployment uses a dedicated service identity, systemd, isolated persistent volumes and an existing authenticated MCP tunnel.

1. Review [ARCHITECTURE.md](ARCHITECTURE.md) and [PROJECT_STATE.md](PROJECT_STATE.md) before selecting a release.
2. Prepare a dedicated non-root service identity, required project runtimes, Git access and supported sandbox/resource controls.
3. Stage and validate the reviewed server separately from any existing deployment. Preserve a rollback path.
4. Configure the workspace registry and command/validation policies.
5. Optionally install the owner-side workspace administration broker from a trusted checkout, following [WORKSPACE_ADMIN.md](WORKSPACE_ADMIN.md).
6. Connect or refresh your MCP client, verify discovery of all eight tools, and smoke-test an isolated workspace before enabling real projects.

Deployment is owner-controlled. The current documentation describes the verified deployment architecture rather than promising a universal one-command installer for every Linux distribution.

## MCP Memory Server — a complementary project

[MCP Memory Server](https://github.com/armanrahmanto/MCP-Memory-Server) is a separate project for persistent AI development context. It helps preserve project knowledge, decisions, progress and continuity across sessions.

**MCP-SSH handles execution; MCP Memory Server handles continuity of knowledge.**

Together they can support longer-running software projects without requiring every new conversation to reconstruct prior decisions. MCP-SSH also has local checkpoint functionality and does not require the Memory Server to operate. External memory integration is optional and must be configured with explicit project identity; it was not enabled in the verified deployment.

## Measured performance

A controlled synthetic coding task compared the conventional legacy workflow with v2. Both completed the same addition fix, including a failed patch, rollback and successful validation.

| Metric | Legacy | v2 |
| --- | ---: | ---: |
| Logical coding calls | 9 | 3 |
| Request body bytes | 673 | 864 |
| Response body bytes | 1,245 | 2,150 |
| Local STDIO workflow time | 0.287 s | 0.450 s |
| Manual interventions during workflow | 0 | 0 |

**66.7% fewer logical coding calls** in this specific benchmark. The v2 workflow was slower and returned larger bodies in this tiny test because of additional safety and evidence. These measurements exclude connector latency, model tokens and JSON-RPC framing. They do not establish general speed, token, CPU or memory savings. Optimized legacy batching could also reduce calls.

See [PROJECT_STATE.md](PROJECT_STATE.md) for benchmark methodology and deployment evidence.

## Current status

As of December 21, 2026, the reviewed v2 release has been deployed and verified with existing approved workspaces. Actual checks include tool discovery, inspection, transactional rollback, validation evidence, Git status, approved workspace provisioning for existing checkouts and pull-only remote connectivity.

Remaining deployment verification includes actual reboot recovery, provisioning a brand-new workspace through the broker, fetching a newer remote head, nonempty production review and genuine client-side interactive command approval. External memory and direct remote publication are not enabled in the verified deployment.

## Documentation

- [Architecture and design](ARCHITECTURE.md)
- [Workspace administration and Git workflow](WORKSPACE_ADMIN.md)
- [Protocol schema](schemas/protocol.json)
- [Development rules](AGENTS.md)
- [Project status, evidence and limitations](PROJECT_STATE.md)
- [Companion MCP Memory Server](https://github.com/armanrahmanto/MCP-Memory-Server)

MCP-SSH is built around a practical principle: give AI enough capability to complete real software engineering work, while keeping execution, authorization and evidence under the owner's control.

### Workflow Efficiency Phase 2
Use local Git status/development_status as the working-state authority; do not
fetch GitHub during routine development. Pass detail=true only for review.
An explicit trusted host JSON mapping `default_validation_profiles` maps each
workspace to an existing configured profile under `profiles`. When configured,
that profile is required for publication; omitted/auto selects it. With no
default, only a unique configured profile is selected automatically. Formal
validation reuses exact revision/context/profile evidence; force=true requests
a fresh run. Existing exact review and publication gates still apply.
Use finalize with artifact_only=true for an artifact handoff, and reconcile
with the verified integration target SHA after GitHub publication. Reconcile
requires an approved remote fetch, fast-forward ancestry and a clean or
exactly matching unstaged tree; it refuses distinct or staged local changes.
Job status includes a compact terminal outcome; use result for details.
No production deployment or benchmark is authorized by this documentation.
