#!/bin/bash
# Run Batch B WP1 PostgreSQL integration tests inside the API Pod against the
# isolated agentone_test database, using the current worktree code.  This does
# not deploy the new image; it validates schema/API code before the build.
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-/root/.kube/config}"

root="$(cd "$(dirname "$0")/.." && pwd)"
api_pod="$(kubectl -n agentone-system get pod -l app=agentone-api \
  -o jsonpath='{.items[0].metadata.name}')"
pg_pod="$(kubectl -n agentone-data get pod -l app=agentone-pg \
  -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
if [ -z "$api_pod" ] || [ -z "$pg_pod" ]; then
  echo "api or PostgreSQL pod not found" >&2
  exit 2
fi

kubectl -n agentone-data exec "$pg_pod" -- sh -c \
  'PGPASSWORD="$POSTGRES_PASSWORD" psql -U agentone -d postgres -tAc \
   "SELECT 1 FROM pg_database WHERE datname='\''agentone_test'\''" \
   | grep -q 1 || PGPASSWORD="$POSTGRES_PASSWORD" createdb -U agentone agentone_test'

base_dsn="$(kubectl -n agentone-system get secret agentone-db \
  -o jsonpath='{.data.dsn}' | base64 -d)"
test_dsn="${base_dsn%/*}/agentone_test"
unset base_dsn

kubectl -n agentone-system exec -i "$api_pod" -- sh -c \
  'rm -rf /tmp/batchb-code /tmp/test_batch_b_app_isolation.py /tmp/test_batch_c_capabilities.py /tmp/test_batch_service_revisions.py; mkdir -p /tmp/batchb-code'
tar -C "$root" -cf - agentone | kubectl -n agentone-system exec -i "$api_pod" -- \
  sh -c 'tar -xf - -C /tmp/batchb-code'
kubectl -n agentone-system exec -i "$api_pod" -- sh -c \
  'umask 077; cat > /tmp/test_batch_b_app_isolation.py' \
  < "$root/tests/test_batch_b_app_isolation.py"
kubectl -n agentone-system exec -i "$api_pod" -- sh -c \
  'umask 077; cat > /tmp/test_batch_c_capabilities.py' \
  < "$root/tests/test_batch_c_capabilities.py"
kubectl -n agentone-system exec -i "$api_pod" -- sh -c \
  'umask 077; cat > /tmp/test_batch_service_revisions.py' \
  < "$root/tests/test_batch_service_revisions.py"
printf 'LEDGER_DSN=%s\n' "$test_dsn" | kubectl -n agentone-system exec -i "$api_pod" -- \
  sh -c 'umask 077; cat > /tmp/batchb.env'
unset test_dsn

kubectl -n agentone-system exec "$api_pod" -- sh -c \
  'cd /tmp; . /tmp/batchb.env; export LEDGER_DSN PYTHONPATH=/tmp/batchb-code:/app:/tmp; \
   python3 -m unittest discover -s /tmp -p "test_batch_*.py" -v; \
   rc=$?; rm -rf /tmp/batchb-code /tmp/test_batch_b_app_isolation.py /tmp/test_batch_c_capabilities.py /tmp/test_batch_service_revisions.py /tmp/batchb.env; exit $rc'
