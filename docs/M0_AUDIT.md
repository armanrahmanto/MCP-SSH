# M0 historical audit — 2026-12-20
Scope: owner requested conversation-history audit, not production modification. Evidence: user-provided source/config excerpts and discussion Dec 16–19; live ping and advertised eight tools Dec 20. Historical evidence is not a current source snapshot.
## Baseline
Python FastMCP STDIO via secure tunnel, non-root service, workspace root and safe_path confinement, bounded output, timeout 1–300s. Historical service hardening: NoNewPrivileges, PrivateTmp, ProtectSystem=full, restrictive umask, restart on failure. Do not publish deployment identifiers or private configuration.
Tools: ping, system_info, test_execution, list_files, read_file, write_file, execute_command, system_status.
Historical command allowlist: git, python, python3, pytest, ls, pwd, df, free, uname. Later assistant reported gitleaks addition and service restart; current allowlist not independently verified. Historical 111/111 tests related to Memory Server work, not evidence of SSH security coverage.
## Findings and disposition
- Preserve transport, health check, bounded reads/output, timeout and non-root execution where compatible.
- Python arbitrary code and Git subcommands defeat executable-name-only allowlist as a security boundary. Require OS sandbox and scoped credentials; validate argv and paths; test symlink escapes, subprocess access and Git hooks/config.
- Workspace path checking does not confine subprocess filesystem access. Cross-project isolation, resource enforcement and race handling unverified.
- Single-operation interface adds calls; combine inspection, atomic patch/validation, and review/publish without hiding failures.
- Durable jobs, replay protection, rollback and structured diagnostics not evidenced; implement and test.
- Historical connectivity interruption followed by recovery; do not infer root cause.
## Gate
Historical audit complete as requested. Current deployed source hash, exact configuration, resource measurements and live security tests remain unverified. M0 full operational baseline remains open; M1 schema design can proceed using historical baseline, but verify these items before compatibility claims, benchmark or deployment. No production changes or security tests performed.
