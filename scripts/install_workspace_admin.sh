#!/bin/bash
# Run once as owner/root from a reviewed checkout; never from an MCP workspace.
set -euo pipefail
[[ $(id -u) == 0 && $# == 1 ]] || { echo "Usage: root bash scripts/install_workspace_admin.sh APPROVED.json"; exit 1; }
approval=$(realpath -- "$1")
cd "$(dirname "$0")/.."
install -d -o root -g root -m 0755 /var/lib/mcp-ssh-admin /var/lib/mcp-ssh-admin/results
install -o root -g root -m 0644 "$approval" /var/lib/mcp-ssh-admin/approved.json
install -o root -g root -m 0700 scripts/workspace_manager.py /usr/local/sbin/workspace
install -o root -g root -m 0700 mcp_ssh/workspace_admin.py /usr/local/sbin/mcp-ssh-workspace-admin
cat > /etc/systemd/system/mcp-ssh-workspace-admin.socket <<'EOF'
[Unit]
Description=Owner-approved MCP SSH workspace administration
[Socket]
ListenStream=/run/mcp-ssh-workspace-admin.sock
SocketUser=root
SocketGroup=mcpdev
SocketMode=0660
RemoveOnStop=yes
[Install]
WantedBy=sockets.target
EOF
cat > /etc/systemd/system/mcp-ssh-workspace-admin.service <<'EOF'
[Unit]
Description=Restricted MCP SSH workspace manager
[Service]
Type=simple
User=root
ExecStart=/usr/bin/python3 -I /usr/local/sbin/mcp-ssh-workspace-admin
UMask=0077
EOF
systemctl daemon-reload
systemctl enable --now mcp-ssh-workspace-admin.socket
# Upgrade an already-running broker, but never interrupt an in-flight job automatically.
echo 'Socket enabled. If upgrading an active broker, restart it only after pending workspace jobs finish. Deploy the reviewed MCP server separately.'
