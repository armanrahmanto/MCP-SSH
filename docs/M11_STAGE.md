# Owner-run staging and cutover gate
Do not replace the old backend yet. Run as root from the reviewed synchronized checkout:
`bash scripts/stage_install.sh "$PWD" mcpdev /home/mcpdev/.venv/bin/python3 <exact reviewed main SHA>`.
This allocates new 1 GiB pilot and 256 MiB state ext4 images, mounted loop/nodev/nosuid; requires 2 GiB free. New root-owned release and host JSON live under /opt/mcp-ssh-v2-stage. State and synthetic pilot are under /var/lib/mcp-ssh-v2-stage. Refuses overwrite. No project data, tunnel configuration, credentials, service entrypoint, boot mounts, or live service changes. If staging fails, retain these isolated paths for diagnosis; do not blindly rerun the installer. Stop the stage unit and unmount only the two stage mounts before removing or rebuilding stage data.
Stage smoke runs in a separate delegated service using the actual production-style STDIO command, lists tools, executes the same three-call v2 coding fixture and reads a synthetic redacted artifact through inspect. It records logical JSON bodies and end-to-end local STDIO elapsed time, not connector wire bytes or model tokens. Record systemd service wall/CPU/RAM separately (includes setup and artifact check). No comparison claim until the legacy fixture is instrumented with matching boundaries.
The stage images persist on disk, but are intentionally not mounted at boot yet. Before cutover, add reviewed mount configuration and RequiresMountsFor for both dedicated paths; verify mounts, private state, owner-approved projects and rollback backups. No automatic migration. The production-target JSON is prepared but not activated. It scopes only the synthetic pilot and deliberately leaves Git publication/MCP Memory unconfigured; continue Git operations through the GitHub connector. Existing Git push remains fail-closed without explicit trusted remote provisioning.
Cutover remains blocked on review of benchmark and recovery evidence, owner-approved workspace inventory, persistent mount configuration, rollback procedure and final gate. Preserve the current tunnel ID, credentials, endpoint, service identity and ExecStart; owner alone performs replacement and restart. Refresh connector tools only after successful cutover; if smoke fails, restore exact prior backend and service drop-in, restart old tunnel and refresh tools.

For the specific owner-reported 740e806 failure (SOURCE_SKIPPED during first read-only inspect), keep both existing images and the staged release. Verify both mountpoints are mounted, add the two missing synthetic AGENTS.md and PROJECT_STATE.md files as the service user without overwriting any existing files, then rerun the exact stage transient smoke command from the installed release. This is safe for that failure because no mutation or benchmark ran. Do not rerun the installer or apply this retry after a failed mutation without reconciliation. The next installer revision seeds both files automatically.

## Verified staging and final preparation
Staging on 740e806 recovered and passed owner STDIO smoke. See PROJECT_STATE.md for M10 measurements and limitations. Owner approved pilot plus a dedicated MCP-SSH development clone; other projects excluded. Run `bash scripts/prepare_cutover.sh "$PWD" <reviewed main SHA>` as root from synchronized checkout. It runs an isolated actual abrupt-worker-death probe, provisions one new 1GiB bounded image, clones the reviewed repository locally without hardlinks as mcpdev, verifies default project context and installs/enables only three stage mount units for boot. It creates a protected backup of old server.py and candidate launcher/drop-in under /root/mcp-ssh-v2-rollback; old service/entrypoint remain unchanged. No tunnel restart. Requires ~1.5GiB free before new allocation. If partial failure, stop and inspect; do not repeat blindly. The configured project unit test profile uses system sandbox Python; missing dependencies must be provisioned/reported separately, no false success. GitHub connector remains publication path. Stage backend release is still 740e806; subsequent PR #44 and preparation-only changes do not modify runtime code. 

After preparation succeeds, owner reviews actual mount/registry/recovery evidence. Only then stop mcp-tunnel.service, install the root-owned candidate launcher at the existing entrypoint, install only the new candidate drop-in, daemon-reload and start the same unit. Verify service active and refresh existing connector tools; inspect pilot and MCP-SSH, then use the approved workflow. If discovery/inspection fails, stop same unit, restore exact backup preserving mode/owner, remove only the new drop-in, reload and start old unit, refresh tools. Keep dedicated mounts and backup intact for diagnosis. No changes to tunnel credentials, identity or transport. No other project migration.

## Activation after verified preflight
Owner preflight on 1f80fdb passed actual crash/replay recovery, dedicated clone/context, all three boot mount units, backup preparation and unchanged legacy service. Agent independently verified mounted/enabled scope and active legacy service. Reboot persistence is configured, not tested by reboot. Proceed only for approved pilot + mcp-ssh scope. Sync the dedicated development copy to the latest reviewed main using the synchronized legacy development checkout, then use the following owner-run commands. No new tunnel, identity, auth, endpoint or unrelated services. This causes brief downtime for the existing MCP tunnel.
```bash
# Run from the reviewed synchronized integration checkout as root.
set -e
backup=/root/mcp-ssh-v2-rollback
drop=/etc/systemd/system/mcp-tunnel.service.d/90-mcp-ssh-v2.conf
test -f "$backup/launcher.py" && test -f "$backup/90-mcp-ssh-v2.conf"
test ! -L /home/mcpdev/server.py && cmp /home/mcpdev/server.py "$backup/server.py"
test ! -e "$drop" && test ! -L "$drop"
for name in pilot state mcp-ssh; do
    mountpoint -q "/var/lib/mcp-ssh-v2-stage/$name"
done
systemctl stop mcp-tunnel.service
install -o root -g root -m 0644 "$backup/launcher.py" /home/mcpdev/server.py
install -d -m 0755 /etc/systemd/system/mcp-tunnel.service.d
install -o root -g root -m 0644 "$backup/90-mcp-ssh-v2.conf" "$drop"
systemctl daemon-reload
systemctl start mcp-tunnel.service
systemctl is-active mcp-tunnel.service
```
Refresh the existing ChatGPT connector's tool discovery. Expected names: workspace, inspect, execute, patch, validate, git, job, checkpoint. Verify workspace/inspect for pilot and mcp-ssh, and unknown workspace denied. Check service status without publishing private configuration. If activation or refreshed tool smoke fails, immediately use rollback (same root shell; do not remove staging data):
```bash
set -e
systemctl stop mcp-tunnel.service
cp -a /root/mcp-ssh-v2-rollback/server.py /home/mcpdev/server.py
rm -f /etc/systemd/system/mcp-tunnel.service.d/90-mcp-ssh-v2.conf
systemctl daemon-reload
systemctl start mcp-tunnel.service
systemctl is-active mcp-tunnel.service
```
Refresh the existing connector again. No automatic production restart by agent. Final acceptance requires verified connector tool discovery and authorized workspace smoke; report failure rather than assuming service active means MCP ready.
