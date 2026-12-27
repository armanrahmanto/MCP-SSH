#!/usr/bin/env bash
# Owner-only, first-time WANUSADA development PostgreSQL provisioning.
set -Eeuo pipefail
umask 022
fail() { echo "ERROR: $*" >&2; exit 1; }
[[ $EUID -eq 0 && $# -eq 1 && $1 =~ ^[0-9a-f]{40}$ ]] || fail "Run as root with exact reviewed release SHA"
SHA=$1
REPO=$(cd "$(dirname "$0")/.." && pwd -P)
[[ $(git -C "$REPO" rev-parse HEAD) == "$SHA" && -z $(git -C "$REPO" status --porcelain) ]] || fail "Expected clean reviewed release"
DST=/opt/mcp-ssh-v2-stage
CFG=$DST/mcp-tunnel.json
PY=/home/mcpdev/.venv/bin/python3
SERVICE=mcp-tunnel.service
VER=18
CLUSTER=mcpwanusada
PG_OS=mcppgwanusada
PG_UNIT=postgresql@$VER-$CLUSTER.service
PG_CFG=/etc/postgresql/$VER/$CLUSTER
PORT=55432
BASE=/var/lib/mcp-postgresql
VOL=$BASE/wanusada
IMAGE=$BASE/wanusada.img
SOCK=/run/mcp-postgresql/wanusada
TMPFILES=/etc/tmpfiles.d/mcp-postgresql-wanusada.conf
DROP=/etc/systemd/system/$PG_UNIT.d
STAMP=$(date +%Y%m%d-%H%M%S)-$$
BACKUP=$DST.backup-$STAMP
NEXT=$DST.next-$STAMP
MOUNT_UNIT=$(systemd-escape --path --suffix=mount "$VOL")
MOUNT_FILE=/etc/systemd/system/$MOUNT_UNIT
FIXTURE=
STOPPED=0
MOVED=0
CREATED=0
SUCCESS=0

cleanup() {
    rc=$?
    trap - EXIT
    if [[ -n $FIXTURE ]]; then
        if mountpoint -q "$FIXTURE"; then umount "$FIXTURE" || true; fi
        rmdir "$FIXTURE" 2>/dev/null || true
    fi
    if (( ! SUCCESS )); then
        echo "Deployment incomplete; retaining new data and diagnostics." >&2
        if (( STOPPED )); then
            systemctl stop "$SERVICE" || true
            if (( MOVED )); then
                if [[ -e $DST ]]; then mv "$DST" "$DST.failed-$STAMP" || exit 1; fi
                mv "$BACKUP" "$DST" || exit 1
            fi
            systemctl start "$SERVICE" || echo "URGENT: restart old MCP service manually" >&2
        fi
        if (( CREATED )); then
            if [[ -f $PG_CFG/start.conf ]]; then printf 'manual\n' > "$PG_CFG/start.conf"; fi
            systemctl daemon-reload || true
            systemctl stop "$PG_UNIT" || true
        fi
    fi
    exit "$rc"
}
trap cleanup EXIT

# Never overwrite an existing cluster, socket or deployment.
[[ -d $DST/mcp_ssh && -d $DST/schemas && ! -L $DST && ! -L $DST/mcp_ssh && ! -L $DST/schemas && -x $PY && -f $CFG ]] || fail "Unexpected existing deployment"
[[ $(systemctl show -p User --value "$SERVICE") == mcpdev ]] || fail "Unexpected MCP service identity"
systemctl is-active --quiet "$SERVICE" || fail "MCP service not active"
systemctl is-active --quiet postgresql@18-main.service || fail "Expected current main cluster online"
MAIN_PID=$(systemctl show -p MainPID --value postgresql@18-main.service)
[[ $MAIN_PID =~ ^[1-9][0-9]*$ ]] || fail "Cannot identify existing main process"
for c in pg_createcluster pg_lsclusters systemd-tmpfiles mkfs.ext4 fallocate mountpoint flock; do command -v "$c" >/dev/null || fail "Missing $c"; done
exec 9>/run/lock/mcp-ssh-register.lock
flock -n 9 || fail "Workspace manager busy; retry after it finishes"
for path in "$PG_CFG" "$VOL" "$IMAGE" "$SOCK" "$TMPFILES" "$DROP" "$MOUNT_FILE" "$BACKUP" "$NEXT"; do
    [[ ! -e $path && ! -L $path ]] || fail "Already exists: $path"
done
! getent passwd "$PG_OS" >/dev/null || fail "Dedicated OS account already exists"
! getent group "$PG_OS" >/dev/null || fail "Dedicated OS group already exists"
if pg_lsclusters --no-header | awk -v p="$PORT" '$3==p {found=1} END {exit !found}'; then fail "Port already assigned to a cluster"; fi
[[ $(df -Pk /var/lib | awk 'END{print $4}') -ge 3145728 ]] || fail "Need at least 3 GiB available on host"
[[ $(awk '/^MemAvailable:/ {print $2}' /proc/meminfo) -ge 524288 ]] || fail "Need at least 512 MiB available RAM"
python3 - "$CFG" <<'PY'
import json, stat, sys
from pathlib import Path
p = Path(sys.argv[1])
s = p.lstat()
assert stat.S_ISREG(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022
for directory in (Path("/var/lib/mcp-postgresql"), Path("/run/mcp-postgresql")):
    if directory.exists() or directory.is_symlink():
        i = directory.lstat()
        assert stat.S_ISDIR(i.st_mode) and i.st_uid == 0 and not i.st_mode & 0o022, "Untrusted PostgreSQL parent"
w = json.loads(p.read_text())["workspaces"]["wanusada"]
assert w.get("postgres") is None, "WANUSADA already configured"
assert isinstance(w["groups"], list) and isinstance(w["executables"], list)
PY
# Make a dedicated OS account and bounded database volume.
CREATED=1
useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$PG_OS"
install -d -m 0755 -o root -g root "$BASE" "$VOL"
(umask 077; set -o noclobber; : > "$IMAGE")
fallocate -l 1024M "$IMAGE"
mkfs.ext4 -q -F -E nodiscard "$IMAGE"
cat > "$MOUNT_FILE" <<EOF
[Unit]
Description=Bounded WANUSADA development PostgreSQL volume
[Mount]
What=$IMAGE
Where=$VOL
Type=ext4
Options=loop,nodev,nosuid,noexec
[Install]
WantedBy=local-fs.target
EOF
systemctl daemon-reload
systemctl start "$MOUNT_UNIT"
mountpoint -q "$VOL"
[[ $(findmnt -n -o FSTYPE --mountpoint "$VOL") == ext4 ]]
# Recreate the security-checked socket directory on each boot.
cat > "$TMPFILES" <<EOF
d /run/mcp-postgresql 0755 root root -
d $SOCK 0755 $PG_OS $PG_OS -
EOF
systemd-tmpfiles --create "$TMPFILES"
pg_createcluster --user="$PG_OS" --group="$PG_OS" --datadir="$VOL/data" \
    --socketdir="$SOCK" --logfile="$VOL/postgresql.log" --port="$PORT" \
    --start-conf=manual "$VER" "$CLUSTER"
# This is the NEW cluster only. No edits to main or global defaults.
cat >> "$PG_CFG/postgresql.conf" <<EOF

# MCP-SSH isolated development instance
listen_addresses = ''
port = $PORT
unix_socket_directories = '$SOCK'
unix_socket_permissions = 0777
external_pid_file = '$SOCK/postmaster.pid'
ssl = off
max_connections = 6
superuser_reserved_connections = 1
shared_buffers = 24MB
work_mem = 2MB
maintenance_work_mem = 16MB
autovacuum_work_mem = 16MB
max_worker_processes = 4
max_parallel_workers = 0
min_wal_size = 32MB
max_wal_size = 128MB
temp_file_limit = 64MB
statement_timeout = '30s'
idle_in_transaction_session_timeout = '30s'
archive_mode = off
log_statement = 'none'
log_min_error_statement = panic
EOF
cat > "$PG_CFG/pg_hba.conf" <<EOF
local postgres $PG_OS peer
local template1 $PG_OS peer
local wanu_dev wanu_app peer map=mcp_wanu
local all all reject
host all all all reject
EOF
printf 'mcp_wanu mcpdev wanu_app\n' > "$PG_CFG/pg_ident.conf"
install -d -m 0755 "$DROP"
cat > "$DROP/90-mcp-limits.conf" <<EOF
[Unit]
RequiresMountsFor=$VOL
After=systemd-tmpfiles-setup.service
[Service]
PIDFile=$SOCK/postmaster.pid
TimeoutStartSec=60s
MemoryMax=256M
CPUQuota=25%
TasksMax=32
EOF
systemctl daemon-reload
systemctl start "$PG_UNIT"
systemctl is-active --quiet "$PG_UNIT"
[[ $(systemctl show -p MainPID --value "$PG_UNIT") == "$(head -n 1 "$VOL/data/postmaster.pid")" ]] || fail "Systemd postmaster PID mismatch"
[[ $(cat "$SOCK/postmaster.pid") == "$(head -n 1 "$VOL/data/postmaster.pid")" ]] || fail "External PID file mismatch"
admin=(runuser -u "$PG_OS" -- /usr/lib/postgresql/18/bin/psql -X -w -v ON_ERROR_STOP=1 -h "$SOCK" -p "$PORT" -U "$PG_OS" -d postgres)
"${admin[@]}" <<'SQL'
CREATE ROLE wanu_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 4;
CREATE DATABASE wanu_dev OWNER wanu_app;
REVOKE CONNECT ON DATABASE postgres, template0, template1, wanu_dev FROM PUBLIC;
GRANT CONNECT ON DATABASE wanu_dev TO wanu_app;
SQL
[[ $("${admin[@]}" -Atq -c "SELECT current_setting('listen_addresses') = '' AND current_setting('unix_socket_directories') = '$SOCK' AND current_setting('port') = '$PORT' AND current_setting('data_directory') = '$VOL/data'") == t ]] || fail "Unexpected cluster settings"
[[ -S $SOCK/.s.PGSQL.$PORT ]] || fail "Missing socket"
[[ $("${admin[@]}" -Atq -c "SELECT NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolreplication AND NOT rolbypassrls AND rolcanlogin FROM pg_roles WHERE rolname = 'wanu_app'") == t ]] || fail "Unexpected workspace role privileges"
[[ $(systemctl show -p MainPID --value postgresql@18-main.service) == "$MAIN_PID" ]] || fail "Existing main process changed"
# Test the ACTUAL reviewed Bubblewrap backend, delegated cgroups and socket,
# without touching WANUSADA source, cache, or the production MCP service.
FIXTURE=$(mktemp -d /run/mcp-pg-gate.XXXXXX)
mount -t tmpfs -o size=128M,nodev,nosuid,nr_inodes=4096 tmpfs "$FIXTURE"
chown mcpdev:mcpdev "$FIXTURE"; chmod 0700 "$FIXTURE"
systemd-run --unit="mcp-ssh-pg-preflight-$STAMP" --wait --pipe --collect \
    --uid=mcpdev --gid=mcpdev --working-directory="$REPO" \
    --property="Delegate=cpu memory pids" --property=DelegateSubgroup=tunnel \
    --property=NoNewPrivileges=yes --property=PrivateTmp=yes \
    --property=ProtectSystem=full --property=UMask=0077 --property=RuntimeMaxSec=90 \
    "$PY" -B -m scripts.postgres_runtime_gate "$FIXTURE" "$PORT"
umount "$FIXTURE"; rmdir "$FIXTURE"; FIXTURE=
# Preserve the host config and every unchanged deployment file.
install -d -m 0755 "$NEXT"
cp -a "$DST/." "$NEXT/"
# These are only copies in the newly created candidate directory.
rm -rf -- "$NEXT/mcp_ssh" "$NEXT/schemas"
git -C "$REPO" archive "$SHA" mcp_ssh schemas | tar -x --no-same-owner -C "$NEXT"
printf '%s\n' "$SHA" > "$NEXT/REVISION"
python3 - "$NEXT/mcp-tunnel.json" "$PORT" <<'PY'
import json, os, stat, sys, tempfile
from pathlib import Path
p = Path(sys.argv[1])
s = p.lstat()
assert stat.S_ISREG(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022
data = json.loads(p.read_text())
w = data["workspaces"]["wanusada"]
assert w.get("postgres") is None
w["postgres"] = {"database":"wanu_dev", "role":"wanu_app", "port":int(sys.argv[2])}
w["groups"] = sorted(set(w["groups"]) | {"postgresql"})
w["executables"] = sorted(set(w["executables"]) | {"psql", "pg_isready"})
fd, tmp = tempfile.mkstemp(dir=p.parent)
with os.fdopen(fd, "w") as f:
    json.dump(data, f, indent=2); f.write("\n")
    os.fchown(f.fileno(), s.st_uid, s.st_gid)
    os.fchmod(f.fileno(), stat.S_IMODE(s.st_mode))
os.replace(tmp,p)
PY
# Switch only after all database/runtime preflight gates succeeded.
STOPPED=1
systemctl stop "$SERVICE"
mv "$DST" "$BACKUP"
MOVED=1
mv "$NEXT" "$DST"
systemctl start "$SERVICE"
sleep 2
systemctl is-active --quiet "$SERVICE"
[[ $(systemctl show -p MainPID --value postgresql@18-main.service) == "$MAIN_PID" ]] || fail "Existing main process changed"
# Boot persistence, only after activation.
systemctl enable "$MOUNT_UNIT"
printf 'auto\n' > "$PG_CFG/start.conf"
systemctl daemon-reload
SUCCESS=1
echo "Owner preflight PASS; MCP connector acceptance still required."
echo "Release: $SHA"
echo "Previous MCP deployment: $BACKUP"
echo "Dedicated cluster: $VER/$CLUSTER, socket $SOCK, port $PORT"
echo "Main PostgreSQL PID unchanged: $MAIN_PID"
