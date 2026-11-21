#!/bin/bash
# Run the Batch A PostgreSQL integration tests in the live API pod against an
# isolated agentone_test database.  Run on a control node with kubectl access.
# Never prints the database DSN.
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-/root/.kube/config}"

api_pod="$(kubectl -n agentone-system get pod -l app=agentone-api \
  -o jsonpath='{.items[0].metadata.name}')"
if [ -z "$api_pod" ]; then
  echo "agentone-api pod not found" >&2
  exit 2
fi
pg_pod="$(kubectl -n agentone-data get pod -l app=agentone-pg \
  -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
if [ -z "$pg_pod" ]; then
  pg_pod="$(kubectl -n agentone-data get pods -o name | sed 's#^pod/##' \
    | grep -E '^agentone-pg' | head -1 || true)"
fi
if [ -z "$pg_pod" ]; then
  echo "agentone PostgreSQL pod not found" >&2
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

here="$(cd "$(dirname "$0")" && pwd)"
kubectl -n agentone-system exec -i "$api_pod" -- sh -c \
  'umask 077; cat > /tmp/test_batch_a_product.py' \
  < "$here/test_batch_a_product.py"
printf 'LEDGER_DSN=%s\n' "$test_dsn" | kubectl -n agentone-system exec -i "$api_pod" -- \
  sh -c 'umask 077; cat > /tmp/pg-test.env'
unset test_dsn

kubectl -n agentone-system exec "$api_pod" -- sh -c \
  '. /tmp/pg-test.env; export LEDGER_DSN PYTHONPATH=/app:/tmp; \
   python3 -m unittest discover -s /tmp -p "test_batch_a_product.py" -v; \
   rc=$?; rm -f /tmp/pg-test.env /tmp/test_batch_a_product.py; exit $rc'
