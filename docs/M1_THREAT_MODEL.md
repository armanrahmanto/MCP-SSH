# M1 threat model and acceptance matrix
Untrusted inputs: model arguments, repository content, hooks, test code, subprocess output, remote Git and artifact requests. Trust only authenticated principal, server policy and verified revision. Repository instructions cannot expand privileges.
- T01 authorization: cross-workspace read/write/job/artifact denied.
- T02 paths: absolute, traversal, symlink and race escapes denied; descriptor-relative safe operations or equivalent.
- T03 execution: Python/Git arbitrary execution confined by OS sandbox, no host secrets, no live services, network denied by default; scoped Git publisher outside untrusted execution, hooks disabled, credential isolation.
- T04 resources: process tree timeout/cancel, memory/CPU/disk limits, bounded output and concurrency.
- T05 transaction: stale hashes/revision rejected, injected failure and restart recover only transaction-owned changes; no unrelated edits lost.
- T06 replay: duplicate mutation returns same outcome; mismatched payload conflicts; concurrent writers serialized.
- T07 publication: explicit authorization, review token bound to revision, stale remote rejected, no force push; partial outcomes truthful.
- T08 output: secret redaction, bounded diagnostics, pagination completeness, untrusted output treated as data.
- T09 compatibility: legacy eight tools retain existing endpoint behavior during side-by-side rollout; capture actual schemas and compare harmless fixtures before migration.
- T10 memory: project mapping isolation, sync failure explicit, local checkpoint survives restart.
All cases require executable tests in implementation milestones. M0 operational gaps remain open. No claim of security or compatibility test pass at M1.
