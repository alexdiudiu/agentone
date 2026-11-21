#!/usr/bin/env bash
set -euo pipefail
backup=/root/agentone-bootstrap-backup-20261119
test -d /var/lib/agentone-local
mountpoint -q /var/lib/agentone-local
test -z "$(podman ps -a -q)"
mkdir -p "$backup" /etc/containers /var/lib/agentone-local/podman
if test -e /etc/containers/storage.conf; then
  cp -an /etc/containers/storage.conf "$backup/podman-storage.conf"
fi
cat > /etc/containers/storage.conf <<'EOF'
[storage]
driver = "overlay"
runroot = "/run/containers/storage"
graphroot = "/var/lib/agentone-local/podman"
EOF
# Cephadm always uses host networking. Keep Podman's default CNI bridge out
# of the Kubernetes CNI config directory; Calico's own configuration stays.
if test -e /etc/cni/net.d/87-podman-bridge.conflist; then
  cp -an /etc/cni/net.d/87-podman-bridge.conflist "$backup/podman-bridge.conflist"
  mv /etc/cni/net.d/87-podman-bridge.conflist /etc/cni/net.d/87-podman-bridge.conflist.disabled
fi
podman info --format json | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d["host"]["cgroupVersion"],d["store"]["graphRoot"])'
cephadm check-host --expect-hostname "$(hostname)"
