#!/usr/bin/env python3
"""Retry a pre-P4 completed request using its original identity and idempotency key."""
import json
import os
import sqlite3
from pathlib import Path
import p1_acceptance as p1

with sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3') as con:
    row=con.execute("SELECT id,idem_key,request_json FROM infra_executions WHERE user_id='user-a' AND state='SUCCEEDED' AND json_extract(request_json,'$._plan.provider_revision')='226b93a8914d69b6' AND json_type(request_json,'$.required_isolation') IS NULL ORDER BY created_at DESC LIMIT 1").fetchone()
assert row, 'No historical request available for upgrade check'
body=json.loads(row[2]);body.pop('_plan',None)
actual=p1.api('POST','/api/v1/executions',body,key=row[1],expected=202)
assert actual['id']==row[0]
assert actual['state']=='SUCCEEDED'
Path(os.environ.get('PROVIDER_ACCEPTANCE_OUTPUT','/opt/agent-one-lab/evidence/p4/legacy-idempotency.json')).write_text(json.dumps({'passed':True,'execution_id':actual['id'],'result':'original historical execution returned without new lease'},indent=2)+'\n')
print('PASS: pre_p4_idempotency_key_returns_original_execution')
