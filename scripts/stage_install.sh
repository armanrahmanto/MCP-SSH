#!/bin/bash
# Administrator-only side-by-side staging. Never changes the existing tunnel.
set -euo pipefail
umask 022
if [[ $EUID -ne 0 || $# -ne 4 ]]; then
    echo "Usage: bash scripts/stage_install.sh <checkout> <service-user> <python> <reviewed-commit>" >&2
    exit 2
fi
repo=$(realpath -e -- "$1")
user=$2
python=$3
sha=$4
uid=$(id -u "$user")
gid=$(id -g "$user")
release=/opt/mcp-ssh-v2-stage
data=/var/lib/mcp-ssh-v2-stage
[[ "$uid" != 0 && "$python" = /* && -x "$python" && "$sha" =~ ^[0-9a-f]{40}$ ]]
[[ "$(runuser -u "$user" -- git -C "$repo" rev-parse HEAD)" == "$sha" ]]
[[ ! -e "$release" && ! -L "$release" && ! -e "$data" && ! -L "$data" ]] || {
    echo "Stage already exists; inspect it instead of overwriting." >&2; exit 2;
}
[[ -x /usr/bin/bwrap ]]
for tool in fallocate mkfs.ext4 mount systemd-run; do command -v "$tool" >/dev/null; done
# Reserve real disk space before formatting fresh, exclusively created images.
[[ $(df -Pk /var/lib | awk 'END {print $4}') -ge 2097152 ]] || {
    echo "At least 2 GiB free disk required for staging." >&2; exit 2;
}
install -d -m 0755 "$release" "$data"
runuser -u "$user" -- git -C "$repo" archive "$sha" mcp_ssh schemas scripts/stage_smoke.py |
    tar -x --no-same-owner --no-same-permissions -C "$release"
printf '%s\n' "$sha" > "$release/REVISION"
for spec in pilot:1024 state:256; do
    name=${spec%:*}
    size=${spec#*:}
    image="$data/$name.img"
    (umask 077; set -o noclobber; : > "$image")
    fallocate -l "${size}M" "$image"
    mkfs.ext4 -q -F -E nodiscard "$image"
    mkdir "$data/$name"
    mount -o loop,nodev,nosuid "$image" "$data/$name"
    mountpoint -q "$data/$name"
    rmdir "$data/$name/lost+found"
    chown "$uid:$gid" "$data/$name"
    chmod 0700 "$data/$name"
done
# Synthetic coding fixture only. No existing repositories are copied or altered.
printf '# Pilot rules\nSynthetic fixture; no production changes.\n' > "$data/pilot/AGENTS.md"
printf '# Pilot state\nFix add() and validate with unittest.\n' > "$data/pilot/PROJECT_STATE.md"
printf 'def add(a, b):\n    return a - b\n' > "$data/pilot/calc.py"
cat > "$data/pilot/test_calc.py" <<'PY'
import unittest
from calc import add

class TestCalc(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(2, 3), 5)
PY
chown "$uid:$gid" "$data/pilot/AGENTS.md" "$data/pilot/PROJECT_STATE.md" \
    "$data/pilot/calc.py" "$data/pilot/test_calc.py"
for unit in mcp-ssh-v2-stage mcp-tunnel; do
    cat > "$release/$unit.json" <<JSON
{
  "principal": "developer",
  "state_directory": "$data/state",
  "delegated_root": "/sys/fs/cgroup/system.slice/$unit.service/mcp-ssh-steps",
  "workspaces": {
    "pilot": {"root": "$data/pilot", "groups": ["python", "inspection", "git_read"], "executables": ["python", "python3", "ls", "cat", "rg", "git"]}
  },
  "profiles": {"pilot": {"unit": [{"argv": ["python3", "-B", "-m", "unittest", "discover"]}]}},
  "remote_targets": {}
}
JSON
done
# Validate the actual staged release under the target service topology,
# using a different transient unit; leave the old backend untouched.
systemd-run --unit=mcp-ssh-v2-stage --wait --pipe --collect --uid="$uid" --gid="$gid" \
    --working-directory="$release" --property="Delegate=cpu memory pids" \
    --property=DelegateSubgroup=tunnel --property=NoNewPrivileges=yes \
    --property=PrivateTmp=yes --property=ProtectSystem=full \
    --property=UMask=0077 --property=RuntimeMaxSec=180 \
    "$python" -B -m scripts.stage_smoke "$release/mcp-ssh-v2-stage.json"
echo "STAGED ONLY: existing tunnel unchanged; mounts are not yet configured at boot."
