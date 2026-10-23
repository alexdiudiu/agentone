#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
test "$(id -u)" = 0
test -c /dev/kvm
mkdir -p /var/lib/libvirt/images/agentone/base /var/lib/libvirt/images/agentone/instances /run/agentone-vm
cd /var/lib/libvirt/images/agentone/base
gpgv --keyring /usr/share/keyrings/ubuntu-cloudimage-keyring.gpg SHA256SUMS.gpg SHA256SUMS
grep 'ubuntu-24.04-minimal-cloudimg-amd64.img$' SHA256SUMS | sha256sum -c -
chmod 0444 ubuntu-24.04-minimal-cloudimg-amd64.img
cd /opt/agent-one-lab
cat > /etc/systemd/system/agentone-vm-broker.service <<'UNIT'
[Unit]
Description=Agent One controlled libvirt VM broker
After=libvirtd.service
Requires=libvirtd.service

[Service]
User=root
WorkingDirectory=/opt/agent-one-lab
ExecStart=/usr/bin/python3 -m vm_broker
Restart=on-failure
RestartSec=2
UMask=0077
RuntimeDirectory=agentone-vm
RuntimeDirectoryPreserve=yes
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/run/agentone-vm /var/lib/libvirt/images/agentone
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now agentone-vm-broker.service
