# Optional workspace PostgreSQL access

Default: disabled. No request field can configure a database endpoint. Root-owned
host JSON only, in the existing workspace object:

```json
"postgres": {"database": "wanu_dev", "role": "wanu_app", "port": 5432}
```

For direct MCP commands, also append `postgresql` to that workspace's existing
groups and `psql`, `pg_isready` to its existing executables. Preserve all other
settings. Existing curated command approval semantics apply. Application
processes can use the socket with existing Rust/Python/JavaScript groups.
An authorization to execute a client is not database authorization.

## Security boundary and administrator prerequisites

Use a **separate disposable development PostgreSQL cluster per enabled
workspace**, not the existing production cluster and not different socket
directories from the same cluster. All MCP sandboxes share the host service
UID; adding a shared-cluster socket with peer authentication does not isolate
workspace identities. A proxy is unnecessary with separate socket-only
clusters, at the cost of per-cluster resource overhead. No TCP listener or
database password is needed. Do not enable a workspace against an existing
production database. Only administrator-controlled provisioning can verify
cluster identity, server configuration, data and role isolation.

- Host endpoint: `/run/mcp-postgresql/<workspace>/.s.PGSQL.<port>`.
  All ancestors above the workspace socket directory must be real, root-owned
  directories not writable by group or others. The workspace socket directory
  must be owned by the dedicated PostgreSQL server's non-root UID (not the MCP
  service UID), not group/other writable, and traversable by the service.
  The server-owned socket must be a real socket with a single link. Do not
  put credentials, cache or repository contents there. Configure startup
  to recreate the directory after reboot. Do not register the socket tree
  or its ancestors as workspace/cache paths.
- Set `listen_addresses = ''`, exactly one `unix_socket_directories` path
  (the dedicated directory above), and the matching port. No socket in the
  default host directory. Use a private bounded data volume and server-side
  systemd CPU/memory/PID limits, small shared_buffers and max_connections;
  set a non-superuser temp_file_limit and idle-session/transaction limits.
  Database server work runs outside the MCP job cgroup; the administrator
  must bound it independently before enabling. Never store production data.
- Use peer authentication with an explicit pg_ident mapping from the actual
  MCP service OS account to only the workspace role. In dedicated cluster
  pg_hba.conf, allow local administrative peer only for the server OS
  administrator and its administrative DB role, then allow exactly the
  workspace database and its role via that map; reject all other local
  connections and all host connections. Do not use trust or broad peer maps.
  Use a dedicated LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
  NOBYPASSRLS role without memberships, owning only the development database.
  Revoke PUBLIC CONNECT on unrelated databases and verify negative access.
  Ensure no foreign server/dblink credentials or privileged extensions.
- The sandbox binds only the single socket file read-only, not the host
  directory, configuration or data. Network namespace remains isolated.
  The socket can carry database traffic despite its read-only bind; this is
  not read-only SQL. Endpoint absence or replacement by a non-socket fails
  the opted-in command closed, without mounting a fallback.
- Never put passwords in host JSON, repository, argv or logs. This
  configuration supplies no password. Connection metadata is nonsecret.
  Don't copy unrelated database secrets into the dedicated database.

## Client conventions

Applications inherit PGHOST=/run/mcp-postgres, PGPORT, PGDATABASE, PGUSER,
and a password-free DATABASE_URL with the percent-encoded Unix socket
directory in its host query parameter. libpq clients can use the PG*
variables; SQLx can use DATABASE_URL; node-postgres can use PG* or an
explicit Unix socket host. Other drivers require their own socket support.
The respective client library or CLI must already be installed in the
sandbox. Do not override these settings with a TCP URL in project .env.

## Deployment acceptance checklist

1. Confirm dedicated cluster identity, role attributes, exact HBA/ident,
   socket ownership, resource bounds and no TCP listener before activation.
   Keep the existing service and configuration backup; deploy only reviewed
   CI-passing code with the normal rollback procedure. Opt in only an
   approved test workspace first.
2. In MCP execute, check psql --version and pg_isready, then
   `psql -X -v ON_ERROR_STOP=1 -c 'SELECT current_database(), current_user'`.
   Verify exact expected database and role. Exercise a rollback-only
   migration (BEGIN; CREATE TABLE ...; INSERT ...; SELECT ...; ROLLBACK;).
3. Attempt login as postgres, connection to another database, access to
   another workspace's socket path, and TCP to the host: all must fail.
   Repeat from a workspace without the opt-in, even using Python socket
   operations. Repeat with a second isolated cluster before rollout to
   multiple workspaces.
4. Run actual project SQLx online check/migration and Python/Node client
   smoke as applicable with installed dependencies. Verify server limits,
   unchanged source revision/lockfile after read-only checks, and previous
   cache/sandbox regression. Test stopped-cluster failure and rollback.
   Unit mocks and skipped runtime gates do not certify these criteria.

To disable, remove only postgres from the root-owned workspace configuration
and optional direct-command grants, then restart via the existing owner
procedure. Stop the dedicated cluster separately; retain its data until the
administrator explicitly decides to remove it. No production cluster
configuration changes are required.

## WANUSADA first-time owner deployment

After confirming no coding or provisioning jobs are running, execute
`bash scripts/deploy_wanusada_postgres.sh <exact-reviewed-checkout-SHA>` as root
from a clean reviewed clone readable by mcpdev. It is deliberately first-time
only (refuses existing dedicated artifacts). It preserves the existing main
cluster, provisions a separate OS account, 1 GiB ext4 image, socket-only
PostgreSQL 18 cluster on socket port 55432, and independent systemd limits
(256 MiB memory, 25% of one CPU, 32 tasks). It runs the real reviewed backend
in a separate delegated temporary service before activating the existing MCP
tunnel. On incomplete execution it retains the new data and stops the new
cluster; if activation was attempted, it restores the previous deployment.
An interrupted/failed provisioning must be reconciled by the owner, not
blindly rerun. After success refresh the connector and run actual WANUSADA
acceptance before claiming deployment success. A second opted-in workspace and project client tests remain separate acceptance
gates; see the recorded evidence below for completed gates.
No existing database contents are copied. Production main is not restarted.

### Dedicated account startup correction
The PostgreSQL instance uses an explicit external PID file inside its private
socket directory; the matching systemd instance drop-in sets PIDFile and a
60-second startup timeout. The cluster owner alone has peer access to template1
for Debian pg_ctlcluster's startup checks; the application still has access
only to its own database. Do not change the main cluster or its PID file.
On an already-running instance, external_pid_file changes require a dedicated
cluster restart during an idle maintenance window; never restart main.

## Recorded runtime evidence — WANUSADA
Owner first-time provisioning succeeded after correcting systemd PID recognition
and the PostgreSQL owner-only template1 startup probe. The dedicated runtime
fixture passed (2.038s). Existing cluster was then restarted with the persistent
PID file and 60s timeout; production main PID did not change. Actual MCP
WANUSADA execute passed psql/pg_isready, expected database and role, SQL migration
fixture with rollback and absence of leftover table, and default host
socket/TCP denial. Elevated login and template1 attempts were rejected. A real
non-opted-in Forex-EA-Lab sandbox had no database environment or reachable
WANUSADA socket. Workspace revision unchanged. After dedicated restart, real
MCP psql worked again. This proves single-workspace socket access and opt-out
isolation, not multiple opted-in clusters, reboot, or all client integrations.

### Rust / SQLx application acceptance — 2026-12-27 WIB
The real WANUSADA application started inside the MCP sandbox using
`cargo run --offline --locked -p wanusada-core --jobs 1`. The initial missing
`cc` blocker was resolved with temporary GCC linker/CC environment settings;
no repository or sandbox policy changes were needed. Debug info and incremental
compilation were disabled for this run. Earlier bounded compilation attempts
reached their deadlines; the persistent cache retained completed work. The
fifth bounded attempt exited 0 in 200.440s with `/ready` HTTP 200 after SQLx
startup/migration. The application was stopped after the probe. A separate
read-only MCP query of `public._sqlx_migrations` returned 8 successful migration
records and zero failures (137ms), on the expected workspace database and role.
Workspace revision remained unchanged, and the build used the locked dependency
set. The `cargo sqlx` CLI is not installed or required for this application run.
No production database changes or resource/timeout increases were made.

WANUSADA PostgreSQL application acceptance: PASS. Python/Node PostgreSQL driver
smokes, cross-isolation between two enabled clusters, stopped-cluster failure,
and full VPS reboot recovery remain unverified. Do not provision or reboot the
host solely to repeat the completed WANUSADA gates.
