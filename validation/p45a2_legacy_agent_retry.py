#!/usr/bin/env python3
import json,sqlite3
from pathlib import Path
import p1_acceptance as p1

with sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3') as con:
    row=con.execute("SELECT id,idem_key,request_json FROM infra_executions WHERE user_id='user-a' AND state='SUCCEEDED' AND json_extract(request_json,'$.task_kind')='byo_agent' AND json_extract(request_json,'$._plan.provider_revision')='51dd3fc789f6d09e' ORDER BY created_at LIMIT 1").fetchone()
assert row,'Missing A1 historical request'
request=json.loads(row[2]);ref=request['_agent']
assert 'dependency_profile' not in ref
actual=p1.api('POST',f"/agentone/v1/service-revisions/{ref['service_revision_id']}/executions",{'expected_workspace_revision':ref['workspace_revision'],'input':request['input']},key=row[1],expected=202)
assert actual['id']==row[0]
assert 'dependency_profile' not in actual['request']['_agent']
Path('/opt/agent-one-lab/evidence/p45a2/legacy-agent-idempotency.json').write_text(json.dumps({'passed':True,'execution_id':actual['id'],'result':'original stdlib A1 execution returned unchanged'},indent=2)+'\n')
print('LEGACY_A1_AGENT_IDEMPOTENCY_PASS')
