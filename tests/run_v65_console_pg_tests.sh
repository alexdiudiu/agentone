#!/bin/bash
# Run the v65 console tenant tests against the preview worker pod and an
# isolated agentone_v65_console_<date>_test database.
#
# Run on a control node with kubectl access (agentone-system / agentone-data).
# The source package must already exist on the node, e.g.:
#   /data/agentone-artifacts/claude/v65-console-20261214/v65-console-src-20261214.tgz
# Never prints the database DSN. Destructive work is limited to the dedicated
# *_test database; it is dropped on exit.
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-/root/.kube/config}"

src="${1:-/data/agentone-artifacts/claude/v65-console-20261214/v65-console-src-20261214.tgz}"
db="${2:-agentone_v65_console_20261214_test}"
case "$db" in
  *"_test") ;;
  *) echo "test database name must end with _test" >&2; exit 2;;
esac
[ -f "$src" ] || { echo "source package not found: $src" >&2; exit 2; }

worker_pod="$(kubectl -n agentone-system get pod -l app=agentone-preview-worker \
  -o jsonpath='{.items[0].metadata.name}')"
[ -n "$worker_pod" ] || { echo "preview worker pod not found" >&2; exit 2; }
pg_pod="$(kubectl -n agentone-data get pods -o name | sed 's#^pod/##' \
  | grep -E '^agentone-pg' | head -1 || true)"
[ -n "$pg_pod" ] || { echo "PostgreSQL pod not found" >&2; exit 2; }

cleanup() {
  kubectl -n agentone-system exec "$worker_pod" -- rm -rf /tmp/v65-console-test \
    >/dev/null 2>&1 || true
  kubectl -n agentone-data exec "$pg_pod" -- sh -c \
    "PGPASSWORD=\"\$POSTGRES_PASSWORD\" psql -U agentone -d postgres -qc 'DROP DATABASE IF EXISTS \"$db\"'" \
    >/dev/null 2>&1 || true
}
trap cleanup EXIT

kubectl -n agentone-data exec "$pg_pod" -- sh -c \
  "PGPASSWORD=\"\$POSTGRES_PASSWORD\" psql -U agentone -d postgres -qc 'DROP DATABASE IF EXISTS \"$db\"'"
kubectl -n agentone-data exec "$pg_pod" -- sh -c \
  "PGPASSWORD=\"\$POSTGRES_PASSWORD\" createdb -U agentone \"$db\""

base_dsn="$(kubectl -n agentone-system get secret agentone-preview-db \
  -o jsonpath='{.data.dsn}' | base64 -d)"
test_dsn="${base_dsn%/*}/${db}"
unset base_dsn

kubectl -n agentone-system exec "$worker_pod" -- mkdir -p /tmp/v65-console-test
kubectl -n agentone-system exec -i "$worker_pod" -- \
  sh -c 'cat > /tmp/v65-console-test/src.tgz' < "$src"
printf 'LEDGER_DSN=%s\n' "$test_dsn" | kubectl -n agentone-system exec -i \
  "$worker_pod" -- sh -c 'umask 077; cat > /tmp/v65-console-test/env'
unset test_dsn
kubectl -n agentone-system exec "$worker_pod" -- \
  sh -c 'tar xzf /tmp/v65-console-test/src.tgz -C /tmp/v65-console-test'

for pattern in test_v65_tenant_console.py test_tenant_session.py \
               test_policy.py test_policy_gate.py test_tenant_members.py \
               test_v65_multitenant_pg.py test_v65_endtoend_pg.py \
               test_policy_pg.py; do
  echo "== $pattern"
  kubectl -n agentone-system exec "$worker_pod" -- \
    sh -c ". /tmp/v65-console-test/env; export LEDGER_DSN PYTHONPATH=/tmp/v65-console-test; \
           cd /tmp/v65-console-test; python3 -m unittest discover -s tests -p '$pattern' -v"
done
