#!/bin/bash
# Apply the pinned ceph-csi 3.15.1 manifests (rendered from the official chart
# 3.15.1 with csi-*-values.json). This is the ONLY supported way to deploy CSI:
# do not hand-edit live DaemonSets, and do not apply the archived Rook manifests.
#
# Render source (kept in sync with the rendered files):
#   helm repo add ceph-csi https://ceph.github.io/csi-charts
#   helm template ceph-rbd    ceph-csi-rbd    -n ceph-csi -f csi-rbd-values.json
#   helm template ceph-cephfs ceph-csi-cephfs -n ceph-csi -f csi-cephfs-values.json
#
# The values files carry the two local requirements:
#   topology.domainLabels = region+zone   (without it RBD PVCs fail with
#                                          "no topology key found on CSINode")
#   nodeplugin.httpMetrics = 18080        (8080 is taken by Cube cube-egress)
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
export KUBECONFIG="${KUBECONFIG:-/root/.kube/config}"

for f in csi-rbd-rendered.yaml csi-cephfs-rendered.yaml; do
  [ -f "${here}/${f}" ] || { echo "missing ${here}/${f}" >&2; exit 1; }
done

kubectl apply -f "${here}/csi-rbd-rendered.yaml"
kubectl apply -f "${here}/csi-cephfs-rendered.yaml"

kubectl -n ceph-csi rollout status ds/ceph-rbd-ceph-csi-rbd-nodeplugin --timeout=180s
kubectl -n ceph-csi rollout status deploy/ceph-rbd-ceph-csi-rbd-provisioner --timeout=180s
kubectl -n ceph-csi rollout status ds/ceph-cephfs-ceph-csi-cephfs-nodeplugin --timeout=180s
kubectl -n ceph-csi rollout status deploy/ceph-cephfs-ceph-csi-cephfs-provisioner --timeout=180s

# Pin the two drift-prone settings in the live objects.
rbd_args="$(kubectl -n ceph-csi get ds ceph-rbd-ceph-csi-rbd-nodeplugin \
  -o jsonpath='{range .spec.template.spec.containers[*]}{.args}{.ports}{"\n"}{end}')"
grep -q -- '--domainlabels=topology.kubernetes.io/region,topology.kubernetes.io/zone' <<<"${rbd_args}" \
  || { echo "ERROR: rbd nodeplugin lost --domainlabels" >&2; exit 1; }
grep -q '18080' <<<"${rbd_args}" \
  || { echo "ERROR: rbd nodeplugin metrics port is not 18080" >&2; exit 1; }

echo "CSI applied and verified."
