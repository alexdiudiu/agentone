#!/bin/bash
# Create/update the Batch A model credential Secret from the caller's
# environment.  The key is never printed and never written to the repository.
#
#   AGENTONE_MODEL_BASE_URL=https://api.example.com \
#   AGENTONE_MODEL_NAME=claude-sonnet-5-5 \
#   AGENTONE_MODEL_KEY=... \
#   ./deploy/phase1/create-model-secret.sh
#
# BASE_URL is the provider root; the API appends /v1/messages.
# Existing agentone-model is kept unless --force is passed.
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-/root/.kube/config}"

force=""
if [ "${1:-}" = "--force" ]; then
  force="--force"
elif [ -n "${1:-}" ]; then
  echo "usage: $0 [--force]" >&2
  exit 2
fi

base="${AGENTONE_MODEL_BASE_URL:-}"
name="${AGENTONE_MODEL_NAME:-}"
key="${AGENTONE_MODEL_KEY:-}"
if [ -z "$base" ] || [ -z "$name" ] || [ -z "$key" ]; then
  echo "AGENTONE_MODEL_BASE_URL, AGENTONE_MODEL_NAME and AGENTONE_MODEL_KEY are required" >&2
  exit 2
fi

if ! kubectl get namespace agentone-system >/dev/null 2>&1; then
  echo "namespace agentone-system is missing; apply deploy/phase1/platform.yaml first" >&2
  exit 2
fi
if kubectl -n agentone-system get secret agentone-model >/dev/null 2>&1 \
    && [ -z "$force" ]; then
  echo "secret agentone-model already exists; refusing to overwrite." >&2
  echo "re-run with --force only when intentionally rotating the model credential." >&2
  unset key
  exit 3
fi

kubectl -n agentone-system create secret generic agentone-model \
  --from-literal=base_url="$base" \
  --from-literal=model="$name" \
  --from-literal=key="$key" \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null
unset key
echo "agentone-model secret applied (model=${name}; key not printed)"
