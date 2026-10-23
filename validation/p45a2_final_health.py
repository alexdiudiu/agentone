#!/usr/bin/env python3
import hashlib,json,sqlite3,subprocess,sys
from pathlib import Path
from urllib.request import urlopen
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from provider.vm import VMAdapter
from provider.dependencies import profile

root=Path('/opt/agent-one-lab');p=root/'evidence/p45a2'
with urlopen('http://127.0.0.1:18100/health') as stream:health=json.load(stream)
assert health['version']=='0.6.0' and health['worker_heartbeat_age']<5
with sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3') as con:
    assert con.execute('SELECT max(version) FROM schema_version').fetchone()[0]==3
    assert not con.execute('PRAGMA foreign_key_check').fetchall()
    assert con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
with urlopen('http://127.0.0.1:3000/sandboxes') as stream:
    assert not [x for x in json.load(stream) if x.get('metadata',{}).get('agentone.provider')=='agentone-single-node-p2']
assert not VMAdapter().list_managed()
assert not list(Path('/var/lib/libvirt/images/agentone/instances').iterdir())
assert not subprocess.check_output(['docker','ps','-aq','--filter','label=agentone.provider=single-node-p1'],text=True).strip()
assert subprocess.check_output(['systemctl','is-active','agentone-provider-lab','agentone-vm-broker'],text=True).splitlines()==['active','active']
checks={}
for name in ('api-acceptance','a1-api-regression','legacy-idempotency','legacy-agent-idempotency','container-api-regression','microvm-api-regression','vm-api-regression','scheduler-api-regression'):
    value=json.loads((p/(name+'.json')).read_text());assert value['passed'],name
    if 'revision' in value:assert value['revision']==health['revision']
    checks[name]={'passed':True,'groups':len(value.get('checks',[]))}
manifest=json.loads((p/'bundle-manifest.json').read_text())
with (root/'dependencies/langgraph-v1.zip').open('rb') as stream:actual=hashlib.file_digest(stream,'sha256').hexdigest()
assert manifest['sha256']==actual==profile('langgraph-v1')['sha256']
assert 'LOCKED_REBUILD_PASS '+actual in (p/'locked-rebuild.log').read_text()
assert 'Ran 38 tests' in (p/'core-tests.log').read_text()
upstream=json.loads((root/'examples/langgraph-agent/upstream/SOURCE.json').read_text())
assert hashlib.sha256((root/'examples/langgraph-agent/upstream/quickstart.mdx').read_bytes()).hexdigest()==upstream['sha256']
report={'passed':True,'provider':health,'schema_version':3,'checks':checks,'core_tests':38,'all_runtime_resources_released':True,
        'bundle_sha256':actual,'upstream_commit':upstream['commit'],'framework_acceptance':True,'model_mode':'deterministic_stub',
        'real_model_acceptance':False,'customer_production_asset_acceptance':False}
(p/'final-health.json').write_text(json.dumps(report,indent=2)+'\n')
print('A2_FRAMEWORK_FINAL_HEALTH_PASS',health['revision'])
