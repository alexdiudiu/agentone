#!/bin/bash
# Create Phase 1 secrets from the live PostgreSQL instance. Never prints them.
# Existing admin token and DB DSN are preserved unless explicitly requested.
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-/root/.kube/config}"

update_dsn="${1:-}"
if [ -n "$update_dsn" ] && [ "$update_dsn" != "--update-db-dsn" ]; then
  echo "usage: $0 [--update-db-dsn]" >&2
  exit 2
fi

if ! kubectl get namespace agentone-system >/dev/null 2>&1; then
  echo "namespace agentone-system is missing; apply deploy/phase1/platform.yaml first" >&2
  exit 2
fi

pass="$(kubectl -n agentone-data get secret agentone-pg -o jsonpath='{.data.POSTGRES_PASSWORD}' | base64 -d)"
ip="$(kubectl -n agentone-data get svc agentone-pg -o jsonpath='{.spec.clusterIP}')"
dsn="postgresql://agentone:${pass}@${ip}:5432/agentone"
unset pass

if kubectl -n agentone-system get secret agentone-db >/dev/null 2>&1; then
  existing="$(kubectl -n agentone-system get secret agentone-db -o jsonpath='{.data.dsn}' | base64 -d)"
  if [ "$existing" = "$dsn" ]; then
    echo "secret agentone-db already matches the live PostgreSQL service; unchanged" >&2
  elif [ "$update_dsn" = "--update-db-dsn" ]; then
    kubectl -n agentone-system create secret generic agentone-db \
      --from-literal=dsn="$dsn" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
    echo "secret agentone-db updated explicitly (--update-db-dsn)" >&2
  else
    echo "secret agentone-db already exists with a different DSN; refusing to overwrite." >&2
    echo "re-run with --update-db-dsn only if the PostgreSQL service/credential really changed." >&2
    unset existing dsn
    exit 3
  fi
else
  kubectl -n agentone-system create secret generic agentone-db \
    --from-literal=dsn="$dsn" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  echo "secret agentone-db created" >&2
fi
unset existing dsn

if kubectl -n agentone-system get secret agentone-auth >/dev/null 2>&1; then
  echo "secret agentone-auth already exists; not rotating the admin token" >&2
  if [ ! -s /root/agentone-phase1/admin-token ]; then
    echo "warning: /root/agentone-phase1/admin-token is missing; the existing token was not printed or rotated" >&2
  fi
  exit 0
fi
token="$(openssl rand -hex 24)"
kubectl -n agentone-system create secret generic agentone-auth \
  --from-literal=token="${token}" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
umask 077
mkdir -p /root/agentone-phase1
printf '%s\n' "${token}" > /root/agentone-phase1/admin-token
unset token
echo "secrets created; admin token stored at /root/agentone-phase1/admin-token (0600)"
