#!/bin/bash
# Owner-run, temporary v3 opt-in and compatibility gate. Never use live state.
set -euo pipefail
umask 022
[[ $EUID -eq 0 && ( $# -eq 3 || $# -eq 4 ) ]] || { echo "Usage: $0 reviewed-release service-user python [reviewed-v2-release]" >&2; exit 2; }
repo=$(realpath -e -- "$1")
uid=$(id -u "$2")
gid=$(id -g "$2")
python=$3
[[ $uid != 0 && "$python" = /* && -x "$python" && -f "$repo/scripts/v3_stage_gate.py" ]]
rollback=()
if [[ $# -eq 4 ]]; then
    previous=$(realpath -e -- "$4")
    [[ "$previous" != "$repo" && -f "$previous/mcp_ssh/__main__.py" ]]
    # Both releases must be owner-provided, not project-writable code.
    for source in "$repo" "$previous"; do
        [[ "$(stat -c %u "$source")" = 0 ]]
        [[ -z "$(find "$source/mcp_ssh" \( ! -uid 0 -o -perm /022 -o -type l \) -print -quit)" ]]
    done
    rollback=("$previous")
fi
base=$(mktemp -d /run/mcp-ssh-v3-gate-XXXXXX)
unit=$(basename "$base")
names=(one two state cache-one cache-two)
cleanup() {
    local name rc=0
    for name in "${names[@]}"; do
        if mountpoint -q "$base/$name"; then
            umount "$base/$name" || { echo "Unmount failed: inspect test mount $name" >&2; rc=1; continue; }
        fi
        [[ ! -d "$base/$name" ]] || rmdir "$base/$name" || rc=1
    done
    for name in legacy.json global.json; do
        [[ ! -f "$base/$name" ]] || unlink "$base/$name" || rc=1
    done
    rmdir "$base" || rc=1
    return "$rc"
}
trap cleanup EXIT
chmod 755 "$base"
for name in "${names[@]}"; do
    mkdir "$base/$name"
    mount -t tmpfs -o "size=128M,nr_inodes=8192,mode=0700,uid=$uid,gid=$gid,nodev,nosuid" tmpfs "$base/$name"
done
# Distinct owner-controlled, offline venvs. No pip/network/system installs.
for name in one two; do
    venv="$base/cache-$name/python-venv"
    /usr/bin/python3 -m venv --without-pip --copies "$venv"
    "$venv/bin/python" -B -c 'import pathlib,sysconfig,sys; p=pathlib.Path(sysconfig.get_path("purelib")); p.mkdir(parents=True,exist_ok=True); (p/"stage_marker.py").write_text("VALUE = "+repr(sys.argv[1])+"\n")' "$name"
done
/usr/bin/python3 - "$base" "$unit" <<'PY'
import copy,json,os,sys
from pathlib import Path
base=Path(sys.argv[1]); unit=sys.argv[2]
config=dict(principal="stage",state_directory=str(base/"state"),
    delegated_root=f"/sys/fs/cgroup/system.slice/{unit}.service/mcp-ssh-steps",
    workspaces={
        "one":dict(root=str(base/"one"),cache=str(base/"cache-one"),groups=["python","git_read"],executables=["python3","git"]),
        "two":dict(root=str(base/"two"),cache=str(base/"cache-two"),groups=["inspection"],executables=["ls"])})
global_config=copy.deepcopy(config)
global_config["global_command_policy"]=dict(revision="stage-only",groups=["python","inspection"],executables=["python3","ls"])
global_config["host_diagnostics"]=dict(operations=["memory","uptime"],services=[unit+".service"])
for name,w in global_config["workspaces"].items():
    w["environment"]=dict(revision="stage-"+name,python_venv=True)
for name,value in [("legacy",config),("global",global_config)]:
    path=base/(name+".json")
    path.write_text(json.dumps(value))
    os.chmod(path,0o644) # synthetic config, no credentials
PY
systemd-run --unit="$unit" --wait --pipe --collect --uid="$uid" --gid="$gid" \
    --working-directory="$repo" --property="Delegate=cpu memory pids" \
    --property=DelegateSubgroup=tunnel --property=NoNewPrivileges=yes \
    --property=ProtectSystem=full \
    --property=UMask=0077 --property=RuntimeMaxSec=180 \
    "$python" -B -m scripts.v3_stage_gate "$base" "${rollback[@]}"
