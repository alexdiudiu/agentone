#!/bin/bash
# Canonical CubeSandbox upgrade entry. Run on a control-plane node as root.
#
# Every override file MUST be listed here. Missing one silently reverts live
# settings (this is how the placement.tolerations regression happened before).
#
# Secrets: cube-runtime.values.yaml (mysql/redis passwords) lives only on the
# node at /root/agentone-cube/, mode 0600. Never copy it into the repo.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"                 # deploy/cluster
chart="${CHART:-/opt/agentone-bootstrap/deploy/cluster/cube-chart-v0.7.3}"
runtime_values="${RUNTIME_VALUES:-/root/agentone-cube/cube-runtime.values.yaml}"
values_public="${VALUES_PUBLIC:-/root/agentone-cube/cube-values-public.yaml}"
values_s3lvol="${here}/cephadm/cube-s3lvol-values.yaml"

export KUBECONFIG="${KUBECONFIG:-/root/.kube/config}"

for f in "${chart}/Chart.yaml" "${chart}/values-cn.yaml" "${values_public}" \
         "${values_s3lvol}" "${runtime_values}"; do
  [ -f "${f}" ] || { echo "missing required file: ${f}" >&2; exit 1; }
done

# Helm release must never be upgraded with a stale chart directory.
grep -q '^version: 0.7.3' "${chart}/Chart.yaml" \
  || { echo "unexpected chart version in ${chart}" >&2; exit 1; }

args=(
  helm upgrade --install cube "${chart}"
  -n cube-system
  -f "${chart}/values-cn.yaml"
  -f "${values_public}"
  -f "${values_s3lvol}"
  -f "${runtime_values}"
  --wait --timeout "${HELM_TIMEOUT:-25m}"
)

printf 'running: %s\n' "${args[*]}"
"${args[@]}"

# Post-checks: the corrected CIDR guard must be the check in force.
grep -q 'cube-cidr-guard' "${chart}/templates/node-bootstrap-daemonset.yaml" \
  || { echo "ERROR: chart lost the cube-cidr-guard init container" >&2; exit 1; }
grep -q 'checkCIDR: false' "${chart}/values.yaml" \
  || { echo "ERROR: upstream CHECK_CIDR is enabled again; it false-positives on cube-dev" >&2; exit 1; }
grep -q 'cidrSkipConflictCheck: false' "${values_s3lvol}" \
  || { echo "ERROR: Service/Pod CIDR preflight is disabled" >&2; exit 1; }

kubectl -n cube-system get ds cube-node >/dev/null
for p in $(kubectl -n cube-system get pods -l app.kubernetes.io/component=cube-node-bootstrap -o name); do
  kubectl -n cube-system logs "${p}" -c cube-cidr-guard 2>/dev/null | grep -q 'ok:' \
    || echo "WARN: guard log not ok yet on ${p}" >&2
done

echo "cube upgrade complete."
