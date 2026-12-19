#!/bin/bash
# Owner-run, temporary test only; never changes the production tunnel or its service.
set -euo pipefail
if [[ $EUID -ne 0 || $# -lt 3 || $# -gt 4 ]]; then
    echo "Usage as root: bash scripts/provision_runtime.sh <release-dir> <service-user> <python-path> [security]" >&2
    exit 2
fi
repo=$(realpath -e -- "$1")
user=$2
python=$3
mode=${4:-runtime}
[[ "$mode" == runtime || "$mode" == security ]] || exit 2
uid=$(id -u "$user")
gid=$(id -g "$user")
[[ "$uid" != 0 && "$python" = /* && -x "$python" && -f "$repo/scripts/runtime_gate.py" ]]
[[ -x /usr/bin/bwrap ]] || { echo "Install bubblewrap first; no host changes made." >&2; exit 2; }
[[ -f /sys/fs/cgroup/cgroup.controllers ]] || { echo "cgroup v2 required." >&2; exit 2; }
volume=$(mktemp -d /run/mcp-ssh-v2-runtime-XXXXXX)
cleanup() {
    if mountpoint -q "$volume"; then
        umount "$volume" || { echo "Unmount failed; inspect $volume manually." >&2; return 1; }
    fi
    rmdir "$volume"
}
trap cleanup EXIT
mount -t tmpfs -o "size=128M,nr_inodes=4096,mode=0700,uid=$uid,gid=$gid,nodev,nosuid" tmpfs "$volume"
systemd-run --unit="$(basename "$volume")" --wait --pipe --collect \
    --uid="$uid" --gid="$gid" --working-directory="$repo" \
    --property="Delegate=cpu memory pids" --property=DelegateSubgroup=tunnel --property=NoNewPrivileges=yes \
    --property=UMask=0077 --property=RuntimeMaxSec=180 \
    "$python" -B -m scripts.runtime_gate "$volume" "$mode"
