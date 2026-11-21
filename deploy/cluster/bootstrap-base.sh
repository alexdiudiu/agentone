#!/usr/bin/env bash
set -euo pipefail
backup=/root/agentone-bootstrap-backup-20261119
mkdir -p "$backup"
for path in /etc/chrony.conf /etc/fstab /etc/default/grub /etc/resolv.conf; do
  if test -e "$path"; then cp -an "$path" "$backup/$(basename "$path")"; fi
done
printf 'nameserver 223.5.5.5\nnameserver 223.6.6.6\noptions timeout:2 attempts:2\n' > /etc/resolv.conf
cat > /etc/chrony.conf <<'EOF'
pool cn.pool.ntp.org iburst
driftfile /var/lib/chrony/drift
makestep 1.0 3
rtcsync
logdir /var/log/chrony
EOF
systemctl enable --now chronyd
systemctl restart chronyd
swapoff -a
sed -i '/^[^#].*[[:space:]]swap[[:space:]]/s/^/# agentone disabled: /' /etc/fstab
cat > /etc/modules-load.d/agentone-k8s.conf <<'EOF'
overlay
br_netfilter
EOF
modprobe overlay
modprobe br_netfilter
cat > /etc/sysctl.d/90-agentone-k8s.conf <<'EOF'
net.ipv4.ip_forward = 1
net.bridge.bridge-nf-call-iptables = 1
net.bridge.bridge-nf-call-ip6tables = 1
EOF
sysctl -p /etc/sysctl.d/90-agentone-k8s.conf
dnf install -y conntrack-tools socat iptables iproute-tc ebtables ethtool tar curl lvm2 xfsprogs
cat > /etc/yum.repos.d/kubernetes.repo <<'EOF'
[kubernetes]
name=Kubernetes v1.32
baseurl=https://pkgs.k8s.io/core:/stable:/v1.32/rpm/
enabled=1
gpgcheck=1
gpgkey=https://pkgs.k8s.io/core:/stable:/v1.32/rpm/repodata/repomd.xml.key
exclude=kubelet kubeadm kubectl cri-tools kubernetes-cni
EOF
dnf install -y kubelet-1.32.13 kubeadm-1.32.13 kubectl-1.32.13 --disableexcludes=kubernetes
if ! grep -q 'systemd.unified_cgroup_hierarchy=1' /etc/default/grub; then
  sed -i 's/^GRUB_CMDLINE_LINUX="/GRUB_CMDLINE_LINUX="systemd.unified_cgroup_hierarchy=1 /' /etc/default/grub
  if test -d /sys/firmware/efi; then
    grub_cfg=$(readlink -f /etc/grub2-efi.cfg)
  else
    grub_cfg=$(readlink -f /etc/grub2.cfg)
  fi
  test -n "$grub_cfg"
  grub2-mkconfig -o "$grub_cfg"
fi
systemctl enable kubelet
printf '\nBASE_BOOTSTRAP_DONE %s\n' "$(hostname)"
kubeadm version -o short
chronyc tracking
