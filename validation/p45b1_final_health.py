#!/usr/bin/env python3
"""Read-only final gate; never exports database rows or memory values."""
import hashlib,json,sqlite3,subprocess,sys
from pathlib import Path
from urllib.request import urlopen
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from provider.cube import CubeAdapter
from provider.vm import VMAdapter
from provider.dependencies import profile
root=Path('/opt/agent-one-lab');p=root/'evidence/p45b1'
with urlopen('http://127.0.0.1:18100/health') as stream:health=json.load(stream)
assert health['version']=='0.7.0' and health['worker_heartbeat_age']<5
checks={}
for name in ('api-acceptance','a2-api-regression','a1-api-regression','container-api-regression','microvm-api-regression','vm-api-regression','scheduler-api-regression','legacy-idempotency','legacy-agent-idempotency'):
    value=json.loads((p/(name+'.json')).read_text());assert value['passed'],name
    if 'revision' in value:assert value['revision']==health['revision'],name
    checks[name]={'passed':True,'groups':len(value.get('checks',[]))}
accept=json.loads((p/'api-acceptance.json').read_text())
assert len(accept['checks'])==6 and not accept['real_model_acceptance'] and not accept['mcp_acceptance']
with sqlite3.connect('file:'+str(root/'backups/provider-pre-p45b1.sqlite3')+'?mode=ro',uri=True) as backup:
    assert backup.execute('PRAGMA quick_check').fetchone()[0]=='ok'
    assert backup.execute('SELECT max(version) FROM schema_version').fetchone()[0]==3
with sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3') as con:
    assert con.execute('SELECT max(version) FROM schema_version').fetchone()[0]==4
    assert not con.execute('PRAGMA foreign_key_check').fetchall()
    assert con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
    assert con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
    namespace=accept['namespace_id']
    assert con.execute('SELECT state FROM memory_namespaces WHERE id=?',(namespace,)).fetchone()[0]=='DELETED'
    assert con.execute('SELECT count(*) FROM memory_documents WHERE namespace_id=?',(namespace,)).fetchone()[0]==0
    # Later denial responses may remain, but deleted namespace responses cannot contain values.
    assert all('value' not in json.loads(row[0]) for row in con.execute("SELECT response_json FROM capability_calls WHERE namespace_id=? AND response_json!=''",(namespace,)))
assert not CubeAdapter(root='/var/lib/agent-one-lab').list_managed()
assert not VMAdapter().list_managed()
assert not list(Path('/var/lib/libvirt/images/agentone/instances').iterdir())
assert not subprocess.check_output(['docker','ps','-aq','--filter','label=agentone.provider=single-node-p1'],text=True).strip()
assert subprocess.check_output(['systemctl','is-active','agentone-provider-lab','agentone-vm-broker'],text=True).splitlines()==['active','active']
with (root/'dependencies/langgraph-v1.zip').open('rb') as stream:actual=hashlib.file_digest(stream,'sha256').hexdigest()
assert actual==profile('langgraph-v1')['sha256']
assert 'Ran 46 tests' in (p/'core-tests.log').read_text()
assert '[quickcheck] OK' in (p/'cube-health-after.txt').read_text()
report={'passed':True,'provider':health,'schema_version':4,'checks':checks,'core_tests':46,'all_runtime_resources_released':True,
        'server_pre_upgrade_backup_readable':True,'deleted_test_memory_content_scrubbed':True,'bundle_sha256':actual,'memory_acceptance':True,
        'model_mode':'deterministic_stub','real_model_acceptance':False,'mcp_acceptance':False}
(p/'final-health.json').write_text(json.dumps(report,indent=2)+'\n')
print('B1_FINAL_HEALTH_PASS',health['revision'])
