#!/bin/bash
# Node-offline-first release drill: VLAN/IP must not be released early.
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
vpc_field() { curl -sS -m 10 -H "$AUTH" "$API/api/vpcs" | python3 -c "import sys,json
d=json.load(sys.stdin)
for v in d['items']:
    if v['id']==sys.argv[1]: print(v['$2'])" "$1"; }

log "allocate drill2 VPC"
D=$(curl -sS -m 10 -X POST -H "$AUTH" -H 'Content-Type: application/json' "$API/api/vpcs" -d '{"name":"drill-offline2"}')
DID=$(echo "$D" | jqget "d['id']"); DVLAN=$(echo "$D" | jqget "d['vlan']")
log "vpc=$DID vlan=$DVLAN"
for i in $(seq 1 30); do R=$(vpc_field "$DID" ready); [ "$R" = "True" ] && break; sleep 3; done
log "ready=$R"
AID=$(curl -sS -m 10 -X POST -H "$AUTH" -H 'Content-Type: application/json' "$API/api/agents" -d "{\"name\":\"drill-offline2-vm\",\"runtime_kind\":\"vm\",\"spec\":{},\"vpc_id\":\"$DID\"}" | jqget "d['id']")
JID=$(curl -sS -m 10 -X POST -H "$AUTH" -H 'Content-Type: application/json' "$API/api/agents/$AID/tasks" -d '{"command":"echo drill2"}' | jqget "d['id']")
for i in $(seq 1 120); do ST=$(curl -sS -m 10 -H "$AUTH" "$API/api/tasks/$JID" | jqget "d['state']"); case "$ST" in SUCCEEDED|FAILED|CANCELLED) break;; esac; sleep 3; done
log "vm task=$ST"

log "take ebn0002 offline BEFORE release"
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 root@172.16.3.12 'systemctl stop kubelet; crictl ps --name netd -q | xargs -r crictl stop >/dev/null; echo stopped' 2>&1 | tail -1
for i in $(seq 1 30); do
  NS=$(kubectl get node ebn0002 --no-headers | awk '{print $2}')
  [ "$NS" != "Ready" ] && break
  sleep 3
done
log "node=$NS"

log "request release while node offline"
for i in 1 2 3; do CODE=$(curl -sS -m 10 -o /dev/null -w "%{http_code}" -X DELETE -H "$AUTH" "$API/api/vpcs/$DID"); log "delete $i -> $CODE"; done
sleep 60
log "state 60s after release: $(vpc_field "$DID" state)"
VPC=$DID bash /tmp/vpc_ip_count.sh
log "VLAN reuse check"; E=$(curl -sS -m 10 -X POST -H "$AUTH" -H 'Content-Type: application/json' "$API/api/vpcs" -d '{"name":"drill-offline2-b"}'); EVLAN=$(echo "$E" | jqget "d['vlan']"); log "new vlan=$EVLAN (releasing=$DVLAN)"; [ "$EVLAN" != "$DVLAN" ] && log "PASS VLAN held while a node has not acknowledged" || log "FAIL VLAN reused early"

log "restart controller while still RELEASING"
kubectl -n agentone-system delete pod -l app=agentone-network-controller >/dev/null
sleep 25
log "state after controller restart: $(vpc_field "$DID" state)"

log "restore ebn0002"
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 root@172.16.3.12 'systemctl start kubelet; echo started' 2>&1 | tail -1
for i in $(seq 1 60); do ST=$(vpc_field "$DID" state); [ "$ST" = "DELETED" ] && break; sleep 5; done
log "final state=$ST (after node + netd ACK)"
VPC=$DID bash /tmp/vpc_ip_count.sh
F=$(curl -sS -m 10 -X POST -H "$AUTH" -H 'Content-Type: application/json' "$API/api/vpcs" -d '{"name":"drill-offline2-c"}'); FVLAN=$(echo "$F" | jqget "d['vlan']")
log "new vlan=$FVLAN"; [ "$FVLAN" = "$DVLAN" ] && log "PASS released VLAN reusable after full ACK" || log "NOTE vlan not reused"
log "DONE drill2 vpc=$DID"
