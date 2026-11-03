"""Post-restart authenticated service and ledger checks; no model or task replay."""
import json
import secrets
import time
from pathlib import Path
from urllib.request import Request,build_opener,ProxyHandler
from provider.db import Store
from provider.memory_forget import ForgetLedger


def main():
    credentials=json.loads(Path('/run/secrets/users.json').read_text());op=build_opener(ProxyHandler({}));headers={'Authorization':'Bearer '+credentials['v02-reviewer']['token']}
    def call(path,body=None):
        h=dict(headers)
        if body is not None:h.update({'Content-Type':'application/json','Idempotency-Key':'restart-'+secrets.token_hex(10)})
        with op.open(Request('http://127.0.0.1:18100/agentone/v3/platform'+path,data=json.dumps(body).encode() if body is not None else None,headers=h),timeout=15) as response:return json.load(response)
    for _ in range(20):
        remote=next(s for s in call('/capability-services') if s['id']=='mcp_remote')
        value=call('/capability-services/mcp_remote/actions',{'action':'verify','expected_revision':remote['revision']})
        if value['health']=='HEALTHY':break
        time.sleep(.5)
    else:raise RuntimeError('Remote service did not recover')
    store=Store();ledger=ForgetLedger.configured();assert ledger is not None
    with store.tx() as con:
        result=ledger.reconcile(con)
        assert result['applied']==0
        assert con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
        assert con.execute("SELECT count(*) FROM capability_resource_leases WHERE state!='RELEASED'").fetchone()[0]==0
    print(json.dumps({'passed':True,'remote_service_recovered':True,'deletion_ledger_preserved':True,'ledger_seq':result['ledger_seq'],'unreleased_main':0,'unreleased_children':0,'model_calls':0}))


if __name__=='__main__':main()
