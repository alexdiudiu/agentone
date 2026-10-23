#!/usr/bin/env python3
import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from urllib.request import urlopen
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from provider.vm import VMAdapter

root=Path('/opt/agent-one-lab');p=root/'evidence/p45a'
with sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3') as con:
    assert con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
    assert con.execute('SELECT max(version) FROM schema_version').fetchone()[0]==2
    assert not con.execute('PRAGMA foreign_key_check').fetchall()
    wid=json.loads((p/'api-acceptance.json').read_text())['workspace_id']
    assert con.execute('SELECT state FROM agent_workspaces WHERE id=?',(wid,)).fetchone()[0]=='DELETED'
    assert con.execute('SELECT sum(size) FROM workspace_snapshots WHERE workspace_id=?',(wid,)).fetchone()[0]==0
    assert all(json.loads(x[0])=={} for x in con.execute('SELECT files_json FROM workspace_snapshots WHERE workspace_id=?',(wid,)))
with urlopen('http://127.0.0.1:18100/health') as r:health=json.load(r)
assert health['version']=='0.5.0' and health['worker_heartbeat_age']<5
with urlopen('http://127.0.0.1:3000/sandboxes') as r:
    assert not [x for x in json.load(r) if x.get('metadata',{}).get('agentone.provider')=='agentone-single-node-p2']
assert not VMAdapter().list_managed()
assert not list(Path('/var/lib/libvirt/images/agentone/instances').iterdir())
assert not subprocess.check_output(['docker','ps','-aq','--filter','label=agentone.provider=single-node-p1'],text=True).strip()
assert subprocess.check_output(['systemctl','is-active','agentone-provider-lab','agentone-vm-broker'],text=True).splitlines()==['active','active']
checks={}
for name in ('api-acceptance','legacy-idempotency','container-api-regression','microvm-api-regression','vm-api-regression','scheduler-api-regression'):
    item=json.loads((p/(name+'.json')).read_text());assert item['passed'],name
    if 'revision' in item: assert item['revision']==health['revision']
    checks[name]={'passed':True,'groups':len(item.get('checks',[]))}
report={'passed':True,'provider':health,'schema_version':2,'checks':checks,'core_tests':31,
        'workspace_deleted_content_verified':True,'foreign_key_check':'passed','all_runtime_resources_released':True,
        'contract_fixture_sha256':hashlib.sha256((root/'examples/agent-contract/agent.py').read_bytes()).hexdigest(),
        'phase':'P4.5A1 platform capability','external_agent_acceptance':'PENDING: LangGraph dependency profile and actual integration',
        'real_model_acceptance':'PENDING: P4.5B'}
(p/'final-health.json').write_text(json.dumps(report,indent=2)+'\n')
print('P45A1_PLATFORM_FINAL_HEALTH_PASS',health['revision'])
