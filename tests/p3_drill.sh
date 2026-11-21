#!/bin/bash
# P3 drills: node offline, concurrent delete, controller restart.
set -u
# Use pre-provisioned SSH keys and verified host keys; never embed passwords.
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 \
  root@172.16.3.12 true || { echo "SSH preflight failed; no drill started" >&2; exit 2; }
export KUBECONFIG=/root/.kube/config
API=http://172.16.3.12:30088
TOKEN=$(kubectl -n agentone-system get secret agentone-auth -o jsonpath='{.data.token}' | base64 -d)
AUTH="Authorization: Bearer $TOKEN"
jqget() { python3 -c "import sys,json;d=json.load(sys.stdin);print($1)"; }

log() { echo "[$(date +%H:%M:%S)] $*"; }

post_vpc() { curl -sS -X POST -H "$AUTH" -H 'Content-Type: application/json' "$API/api/vpcs" -d "{\"name\":\"$1\"}"; }
vpc_field() { curl -sS -H "$AUTH" "$API/api/vpcs" | python3 -c "import sys,json
d=json.load(sys.stdin)
for v in d['items']:
    if v['id']==sys.argv[1]: print(v['$2'])" "$1"; }

log "allocate drill VPC"
D=$(post_vpc drill-a); DID=$(echo "$D" | jqget "d['id']"); DVLAN=$(echo "$D" | jqget "d['vlan']")
log "vpc=$DID vlan=$DVLAN cidr=$(echo "$D" | jqget "d['cidr']")"
for i in $(seq 1 20); do
  R=$(vpc_field "$DID" ready); [ "$R" = "True" ] && break; sleep 3
done
log "ready=$R"

log "create VM agent on drill VPC + one task (IP ledger row)"
AID=$(curl -sS -X POST -H "$AUTH" -H 'Content-Type: application/json' "$API/api/agents" -d "{\"name\":\"drill-vm\",\"runtime_kind\":\"vm\",\"spec\":{},\"vpc_id\":\"$DID\"}" | jqget "d['id']")
JID=$(curl -sS -X POST -H "$AUTH" -H 'Content-Type: application/json' "$API/api/agents/$AID/tasks" -d '{"command":"echo drill"}' | jqget "d['id']")
for i in $(seq 1 120); do
  ST=$(curl -sS -H "$AUTH" "$API/api/tasks/$JID" | jqget "d['state']")
  case "$ST" in SUCCEEDED|FAILED|CANCELLED) break;; esac
  sleep 3
done
log "vm task state=$ST"

log "request release"
for i in $(seq 1 5); do
  CODE=$(curl -sS -o /dev/null -w "%{http_code}" -X DELETE -H "$AUTH" "$API/api/vpcs/$DID")
  log "release attempt $i -> $CODE"
done
sleep 2
log "state after release: $(vpc_field "$DID" state) generation=$(vpc_field "$DID" generation)"

log "allocate another VPC during RELEASING (VLAN must differ)"
E=$(post_vpc drill-b); EVLAN=$(echo "$E" | jqget "d['vlan']")
log "new vlan=$EVLAN (releasing vlan=$DVLAN)"; [ "$EVLAN" != "$DVLAN" ] && log "PASS vlan not reused while RELEASING" || log "FAIL vlan reused early"

log "vpc_ips rows while RELEASING:"
VPC=$DID bash /tmp/vpc_ip_count.sh

log "restart network controller"
kubectl -n agentone-system delete pod -l app=agentone-network-controller >/dev/null
kubectl -n agentone-system rollout status deploy/agentone-network-controller --timeout=120s | tail -1
sleep 5
log "state after controller restart: $(vpc_field "$DID" state)"

log "offline ebn0002: stop kubelet + netd container"
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 root@172.16.3.12 'systemctl stop kubelet; crictl ps --name agentone-netd -q | xargs -r crictl stop >/dev/null; echo stopped' 2>&1 | tail -1
sleep 45
log "node status: $(kubectl get node ebn0002 --no-headers | awk '{print $2}')"
log "state with stale node: $(vpc_field "$DID" state)"
VPC=$DID bash /tmp/vpc_ip_count.sh

log "restore ebn0002"
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 root@172.16.3.12 'systemctl start kubelet; echo started' 2>&1 | tail -1
for i in $(seq 1 60); do
  ST=$(vpc_field "$DID" state); [ "$ST" = "DELETED" ] && break
  sleep 5
done
log "final state=$ST after recovery"
VPC=$DID bash /tmp/vpc_ip_count.sh

log "allocate after finish (may reuse vlan $DVLAN)"
F=$(post_vpc drill-c); FVLAN=$(echo "$F" | jqget "d['vlan']")
log "new vlan=$FVLAN"
[ "$FVLAN" = "$DVLAN" ] && log "PASS released vlan reusable only after cleanup" || log "NOTE vlan not reused (another was free)"
log "DONE drill vpc=$DID"
