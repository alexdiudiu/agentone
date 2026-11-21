#!/usr/bin/env bash
# Install pinned, verified upstream artifacts; no disk formatting or cluster init.
set -euo pipefail
cd /opt/agentone-bootstrap/artifacts
printf '%s\n' \
 '0083d2a4c2e77eeb20e55b6d955822fb957ff386c0c23959c8b27f598317586c  containerd-2.1.9-linux-amd64.tar.gz' \
 '50dcc0b257d724fe07f3852c2dda52340223f038227c7572644eec870741223e  runc.amd64' | sha256sum -c -
tar -xzf containerd-2.1.9-linux-amd64.tar.gz -C /usr/local
install -m 0755 runc.amd64 /usr/local/sbin/runc
install -m 0644 containerd.service /etc/systemd/system/containerd.service
mkdir -p /etc/containerd
if test -e /etc/containerd/config.toml; then
  cp -an /etc/containerd/config.toml /root/agentone-bootstrap-backup-20261119/containerd-config.toml
fi
/usr/local/bin/containerd config default > /etc/containerd/config.toml
sed -i 's/SystemdCgroup = false/SystemdCgroup = true/' /etc/containerd/config.toml
cat > /etc/crictl.yaml <<'EOF'
runtime-endpoint: unix:///run/containerd/containerd.sock
image-endpoint: unix:///run/containerd/containerd.sock
timeout: 30
debug: false
EOF
systemctl daemon-reload
systemctl enable containerd
/usr/local/bin/containerd --version
/usr/local/sbin/runc --version
grep -n 'SystemdCgroup' /etc/containerd/config.toml
printf 'RUNTIME_INSTALLED_NOT_STARTED %s\n' "$(hostname)"
