#!/bin/bash
# Verify that an immutable image tag is present and runnable on every node
# without pulling from a registry.  Run on a control node.
#
#   ./deploy/phase1/verify-image.sh agentone/phase1:batch-a-v9
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-/root/.kube/config}"
image="${1:-}"
if [ -z "$image" ]; then
  echo "usage: $0 <image:tag>" >&2
  exit 2
fi

ok=0
missing=0
for node in $(kubectl get nodes -o name | sed 's#^node/##'); do
  name="agentone-imgchk-$(echo "$node" | tr -c 'a-z0-9' '-' | sed 's/-*$//' | cut -c1-40)"
  kubectl -n agentone-system delete pod "$name" --ignore-not-found >/dev/null 2>&1 || true
  kubectl -n agentone-system run "$name" \
    --image="$image" --image-pull-policy=Never --restart=Never \
    --command -- /bin/true \
    --overrides="{\"spec\":{\"nodeName\":\"${node}\",\"tolerations\":[{\"key\":\"node-role.kubernetes.io/control-plane\",\"operator\":\"Exists\",\"effect\":\"NoSchedule\"},{\"key\":\"cube.tencent.com/control\",\"operator\":\"Exists\",\"effect\":\"NoSchedule\"}]}}" \
    >/dev/null
  phase=""
  reason=""
  for _ in $(seq 1 30); do
    phase="$(kubectl -n agentone-system get pod "$name" -o jsonpath='{.status.phase}' 2>/dev/null || true)"
    reason="$(kubectl -n agentone-system get pod "$name" -o jsonpath='{.status.containerStatuses[0].state.waiting.reason}' 2>/dev/null || true)"
    case "$phase" in
      Succeeded|Failed) break ;;
    esac
    case "$reason" in
      ErrImageNeverPull|ImagePullBackOff|InvalidImageName) break ;;
    esac
    sleep 1
  done
  if [ "$phase" = "Succeeded" ]; then
    echo "OK      ${node}  ${image}"
    ok=$((ok + 1))
  else
    echo "MISSING ${node}  ${image}  phase=${phase:-unknown} reason=${reason:-unknown}"
    missing=$((missing + 1))
  fi
  kubectl -n agentone-system delete pod "$name" --ignore-not-found >/dev/null 2>&1 || true
done

echo "verified=${ok} missing=${missing}"
[ "$missing" -eq 0 ]
