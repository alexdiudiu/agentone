#!/bin/bash
# Pre-deployment backup for the Batch A rollout.  Run on a control node with
# kubectl access.  Never prints Secret values or database credentials.
#
#   ./deploy/phase1/backup-before-batch-a.sh
#
# Writes /root/agentone-backups/<timestamp>/ with:
#   cluster/       nodes, pods, deployments, configmaps, PVCs, Secret names
#   images.txt     current image references per Deployment
#   agentone.dump  pg_dump -Fc of the agentone database
#   rollback.md    explicit rollback steps
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-/root/.kube/config}"

root="${AGENTONE_BACKUP_ROOT:-/root/agentone-backups}"
ts="$(date +%Y%m%d-%H%M%S)"
dir="${root}/${ts}"
umask 077
mkdir -p "${dir}/cluster"

kubectl get nodes -o wide > "${dir}/cluster/nodes.txt"
kubectl get pods -A -o wide > "${dir}/cluster/pods.txt"
kubectl get pvc -A > "${dir}/cluster/pvc.txt"
kubectl -n agentone-system get deploy -o yaml > "${dir}/cluster/agentone-deployments.yaml"
kubectl -n agentone-system get cm -o yaml > "${dir}/cluster/agentone-configmaps.yaml"
kubectl -n agentone-system get secret --no-headers -o custom-columns=NAME:.metadata.name \
  > "${dir}/cluster/agentone-secret-names.txt"
kubectl -n agentone-data get pods -o wide > "${dir}/cluster/pg-pods.txt"
kubectl -n agentone-system get deploy -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.spec.template.spec.containers[*].image}{"\n"}{end}' \
  > "${dir}/images.txt"

pgpod="$(kubectl -n agentone-data get pod -l app=agentone-pg -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
if [ -z "${pgpod}" ]; then
  pgpod="$(kubectl -n agentone-data get pods -o name | sed 's#^pod/##' | grep -E '^agentone-pg' | head -1 || true)"
fi
if [ -z "${pgpod}" ]; then
  echo "could not find the agentone PostgreSQL pod in agentone-data" >&2
  exit 3
fi

kubectl -n agentone-data exec "${pgpod}" -- sh -c \
  'PGPASSWORD="$POSTGRES_PASSWORD" pg_dump -U agentone -Fc agentone' \
  > "${dir}/agentone.dump"
if [ ! -s "${dir}/agentone.dump" ]; then
  echo "database dump is empty" >&2
  exit 4
fi
if [ "$(head -c 5 "${dir}/agentone.dump")" != "PGDMP" ]; then
  echo "database dump does not look like pg_dump custom format" >&2
  exit 4
fi
sha256sum "${dir}/agentone.dump" > "${dir}/agentone.dump.sha256" 2>/dev/null \
  || shasum -a 256 "${dir}/agentone.dump" > "${dir}/agentone.dump.sha256"

cat > "${dir}/rollback.md" <<'EOF'
# Batch A rollback

1. Stop new work: scale the worker to 0 and keep the API read-only if needed.
2. Re-apply the saved pre-deploy manifests:
     kubectl apply -f cluster/agentone-deployments.yaml
     kubectl apply -f cluster/agentone-configmaps.yaml
   Confirm images in images.txt are the previous immutable tags.
3. The Batch A schema change is additive (new tables/columns/indexes).  The
   previous image can run against it; it ignores the new product tables.
4. Only if data repair is needed, restore agentone.dump into a NEW database
   (agentone_restore), verify it, then switch the DSN explicitly with
   ./deploy/phase1/create-secrets.sh --update-db-dsn.  Do not overwrite the
   live database in place unless you have a second verified backup.
5. Re-run the pre-deployment smoke checks before declaring rollback complete.
EOF
find "${dir}" -type f -exec chmod 600 {} + 2>/dev/null || true

echo "backup written: ${dir}"
echo "database dump: ${dir}/agentone.dump"
echo "current images: ${dir}/images.txt"
echo "rollback plan: ${dir}/rollback.md"
