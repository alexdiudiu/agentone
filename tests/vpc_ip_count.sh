#!/bin/bash
export KUBECONFIG=/root/.kube/config
P=$(kubectl -n agentone-system get pods -l app=agentone-api -o name | head -1 | cut -d/ -f2)
kubectl -n agentone-system exec "$P" -- env VPC="$VPC" python3 -c '
import os
from provider import task_ledger
l = task_ledger.Ledger(os.environ["AGENTONE_DB_DSN"])
with l._tx() as con:
    print("vpc_ips_count", con.run("SELECT count(*) FROM vpc_ips WHERE vpc_id=:v", v=os.environ["VPC"])[0][0])
'
