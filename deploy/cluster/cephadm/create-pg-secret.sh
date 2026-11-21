#!/bin/bash
# Create the platform PostgreSQL credentials once. Re-running must NOT rotate
# the password behind a live database, so it refuses if the Secret exists.
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-/root/.kube/config}"

if kubectl -n agentone-data get secret agentone-pg >/dev/null 2>&1; then
  echo "secret agentone-pg already exists; not rotating credentials" >&2
  exit 1
fi
pass="$(openssl rand -hex 24)"
kubectl -n agentone-data create secret generic agentone-pg \
  --from-literal=POSTGRES_DB=agentone \
  --from-literal=POSTGRES_USER=agentone \
  --from-literal=POSTGRES_PASSWORD="${pass}" \
  --dry-run=client -o yaml | kubectl apply -f -
unset pass
echo "secret agentone-pg created (password not printed)"
