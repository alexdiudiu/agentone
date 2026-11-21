#!/usr/bin/env bash
# Read-only host inventory. Does not install packages or alter host configuration.
set +e
section() { printf '\n### %s\n' "$1"; }
section identity
date -Is
hostnamectl
cat /etc/os-release
uname -a
section cpu
lscpu
section memory
free -b
section disks
lsblk -b -o NAME,PATH,SIZE,TYPE,FSTYPE,MOUNTPOINT,MODEL,SERIAL,ROTA
ls -l /dev/disk/by-id
findmnt -rn -o SOURCE,TARGET,FSTYPE,OPTIONS
df -hT
pvs
vgs
lvs
cat /proc/mdstat
section pci
lspci -nn
section virtualization
ls -l /dev/kvm /dev/vhost-net /dev/net/tun
lsmod | rg 'kvm|vhost|tun' || lsmod | grep -E 'kvm|vhost|tun'
section network
ip -br address
ip -d link show
ip route show table main
ip -6 route show table main
for f in /proc/net/bonding/*; do
  test -f "$f" && cat "$f"
done
for n in /sys/class/net/*; do
  printf '\nINTERFACE %s\n' "${n##*/}"
  cat "$n/speed" "$n/mtu" 2>/dev/null
done
cat /etc/resolv.conf
section services
systemctl is-active kubelet containerd docker libvirtd firewalld chronyd
systemctl is-enabled kubelet containerd docker libvirtd firewalld chronyd
ss -lntup
section security
getenforce
swapon --show
sysctl net.ipv4.ip_forward net.bridge.bridge-nf-call-iptables vm.max_map_count
section time
timedatectl
chronyc tracking
section packages
rpm -q kernel containerd docker-ce kubelet kubeadm kubectl lvm2 xfsprogs ceph-common qemu-kvm libvirt
section capacity_usage
uptime
ps -eo comm,%cpu,%mem --sort=-%mem | head -16
section outbound_https
for url in https://registry.k8s.io/v2/ https://quay.io/v2/ https://github.com https://cube-sandbox-cn.tencentcloudcr.com/v2/; do
  curl -I -sS --connect-timeout 4 --max-time 8 -o /dev/null -w "$url http=%{http_code} remote=%{remote_ip}\n" "$url"
done
