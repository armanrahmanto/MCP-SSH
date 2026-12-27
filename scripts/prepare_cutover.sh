#!/bin/bash
# Owner-only preparation. Does not stop or modify the existing tunnel service.
set -euo pipefail
umask 022
[[ $EUID -eq 0 && $# -eq 2 ]] || { echo "Usage: bash scripts/prepare_cutover.sh <checkout> <reviewed SHA>"; exit 2; }
repo=$(realpath -e -- "$1")
sha=$2
user=mcpdev
python=/home/mcpdev/.venv/bin/python3
release=/opt/mcp-ssh-v2-stage
data=/var/lib/mcp-ssh-v2-stage
backup=/root/mcp-ssh-v2-rollback
[[ "$sha" =~ ^[0-9a-f]{40}$ && "$(runuser -u "$user" -- git -C "$repo" rev-parse HEAD)" == "$sha" ]]
[[ "$(cat "$release/REVISION")" == 740e8066263f97103bdb4d458643539d3dcc86fe ]]
[[ "$(systemctl show -p User --value mcp-tunnel.service)" == "$user" ]]
[[ "$(systemctl show -p KillMode --value mcp-tunnel.service)" == control-group ]]
[[ -z "$(systemctl show -p DropInPaths --value mcp-tunnel.service)" ]]
systemctl is-active --quiet mcp-tunnel.service
[[ -f /home/mcpdev/server.py && ! -L /home/mcpdev/server.py ]]
[[ ! -e "$backup" && ! -L "$backup" && ! -e "$data/mcp-ssh" && ! -e "$data/mcp-ssh.img" ]]
verify_mount() {
    local name=$1 source
    mountpoint -q "$data/$name"
    source=$(findmnt -n -o SOURCE --mountpoint "$data/$name")
    [[ "$(losetup -n -O BACK-FILE "$source")" == "$data/$name.img" ]]
    [[ "$(findmnt -n -o FSTYPE --mountpoint "$data/$name")" == ext4 ]]
}
for name in pilot state; do verify_mount "$name"; done
for name in pilot state mcp-ssh; do
    unit=$(systemd-escape --path --suffix=mount "$data/$name")
    [[ ! -e "/etc/systemd/system/$unit" && ! -L "/etc/systemd/system/$unit" ]]
done
[[ $(df -Pk /var/lib | awk 'END {print $4}') -ge 1572864 ]]
systemd-run --unit=mcp-ssh-v2-recovery --wait --pipe --collect --uid="$user" --gid="$(id -g "$user")" \
    --working-directory="$repo" --property="Delegate=cpu memory pids" \
    --property=DelegateSubgroup=tunnel --property=NoNewPrivileges=yes --property=PrivateTmp=yes \
    --property=ProtectSystem=full --property=UMask=0077 --property=RuntimeMaxSec=60 \
    "$python" -B -m scripts.recovery_gate
# New dedicated project copy; never move or replace the original workspace.
image="$data/mcp-ssh.img"
(umask 077; set -o noclobber; : > "$image")
fallocate -l 1024M "$image"
mkfs.ext4 -q -F -E nodiscard "$image"
mkdir "$data/mcp-ssh"
mount -o loop,nodev,nosuid "$image" "$data/mcp-ssh"
verify_mount mcp-ssh
rmdir "$data/mcp-ssh/lost+found"
chown "$user:$(id -g "$user")" "$data/mcp-ssh"
chmod 0700 "$data/mcp-ssh"
runuser -u "$user" -- git -c core.hooksPath=/dev/null clone --no-local --no-hardlinks --no-checkout "$repo" "$data/mcp-ssh"
runuser -u "$user" -- git -C "$data/mcp-ssh" -c core.hooksPath=/dev/null checkout --detach "$sha"
runuser -u "$user" -- git -C "$data/mcp-ssh" remote set-url origin https://github.com/armanrahmanto/MCP-SSH.git
# Validate project context and volume before writing the candidate config.
(cd "$repo"; runuser -u "$user" -- "$python" -B - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from mcp_ssh.command_policy import CommandPolicy
from mcp_ssh.context import ContextService
from mcp_ssh.disk_guard import check_volume
from mcp_ssh.registry import Registry, Workspace
root=Path("/var/lib/mcp-ssh-v2-stage/mcp-ssh")
check_volume(root)
with TemporaryDirectory() as state:
    registry=Registry({"mcp-ssh":Workspace(root,frozenset({"developer"}),CommandPolicy(frozenset(),frozenset()))})
    reply=ContextService(registry,state).run("developer","workspace",{"version":"1.0","workspace_id":"mcp-ssh","request_id":"preflight","action":"inspect","payload":{}})
    assert reply["status"]=="ok" and len(reply["data"]["rules"])==2,reply
print("Dedicated MCP-SSH workspace and default context: PASS")
PY
)
# Candidate files in a root-private backup directory; no active backend replacement.
install -d -m 0700 "$backup"
cp -a /home/mcpdev/server.py "$backup/server.py"
cp -a "$release/mcp-tunnel.json" "$backup/pilot-only.json"
python3 - "$release/mcp-tunnel.json" "$data/mcp-ssh" <<'PY'
import json,os,sys,tempfile
from pathlib import Path
path=Path(sys.argv[1])
cfg=json.loads(path.read_text())
assert set(cfg["workspaces"])=={"pilot"} and not cfg["remote_targets"]
cfg["workspaces"]["mcp-ssh"]={"root":sys.argv[2],"groups":["python","inspection","git_read"],"executables":["python", "python3","ls","cat","rg","git"]}
cfg["profiles"]["mcp-ssh"]={"unit":[{"argv":["python3","-B","-m","unittest","discover","-s","tests"]}]}
with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,delete=False) as out:
    json.dump(cfg,out,indent=2); out.write("\n"); os.fchmod(out.fileno(),0o644)
os.replace(out.name,path)
PY
cat > "$backup/launcher.py" <<'PY'
import os
os.chdir("/opt/mcp-ssh-v2-stage")
os.execv("/home/mcpdev/.venv/bin/python3",[
    "/home/mcpdev/.venv/bin/python3","-B","-m","mcp_ssh",
    "--prepare-delegation","/opt/mcp-ssh-v2-stage/mcp-tunnel.json"])
PY
cat > "$backup/90-mcp-ssh-v2.conf" <<EOF
[Service]
Delegate=cpu memory pids
DelegateSubgroup=tunnel
RequiresMountsFor=$data/pilot $data/state $data/mcp-ssh
EOF
# Install mount units for only the new isolated workspace/state filesystems.
for name in pilot state mcp-ssh; do
    unit=$(systemd-escape --path --suffix=mount "$data/$name")
    (set -C; cat > "/etc/systemd/system/$unit" <<EOF
[Unit]
Description=MCP SSH v2 dedicated $name filesystem
[Mount]
What=$data/$name.img
Where=$data/$name
Type=ext4
Options=loop,nodev,nosuid
[Install]
WantedBy=local-fs.target
EOF
    )
done
systemctl daemon-reload
for name in pilot state mcp-ssh; do
    unit=$(systemd-escape --path --suffix=mount "$data/$name")
    systemctl enable "$unit"
    systemctl is-enabled --quiet "$unit"
    verify_mount "$name"
done
cmp /home/mcpdev/server.py "$backup/server.py"
systemctl is-active --quiet mcp-tunnel.service
echo "PREPARED ONLY: recovery PASS, pilot + MCP-SSH, boot mount units enabled, rollback backup ready."
echo "Existing tunnel and server.py unchanged; do not activate until gate reviewed."
