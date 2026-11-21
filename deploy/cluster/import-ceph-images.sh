#!/usr/bin/env bash
set -euo pipefail
expected=/opt/agentone-bootstrap/CEPH-SHA256SUMS
if test "$(hostname)" = hci0001; then
  cd /opt/agentone-bootstrap/public-artifacts
else
  mkdir -p /opt/agentone-bootstrap/storage-images
  cd /opt/agentone-bootstrap/storage-images
  while read -r digest name; do
    if ! printf '%s  %s\n' "$digest" "$name" | sha256sum -c - >/dev/null 2>&1; then
      curl -fsSL --retry 2 --connect-timeout 5 --max-time 300 \
        -o "$name.part" "http://10.34.3.15:18081/$name"
      printf '%s  %s\n' "$digest" "$name.part" | sha256sum -c -
      mv "$name.part" "$name"
    fi
  done < "$expected"
fi
sha256sum -c "$expected"
while read -r digest name; do
  ctr -n k8s.io images import --platform linux/amd64 "$name"
done < "$expected"
printf 'CEPH_IMAGES_IMPORTED %s\n' "$(hostname)"
