#!/usr/bin/env python3
"""Final evidence and private-state assertions; outputs only aggregate facts."""
import hashlib,json,os,sqlite3,stat,subprocess,sys
from pathlib import Path
from urllib.request import urlopen
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from provider.cube import CubeAdapter
from provider.vm import VMAdapter
from provider.dependencies import profile
root=Path('/opt/agent-one-lab');p=root/'evidence/p45b2'
with urlopen('http://127.0.0.1:18100/health') as f:health=json.load(f)
assert health['version']=='0.8.0' and health['worker_heartbeat_age']<5
release=json.loads((p/'release-validation.json').read_text())
assert release['final_revision']==health['revision']
checks={}
for name in ('api-acceptance','b1-api-regression','a2-api-regression','a1-api-regression','container-api-regression','microvm-api-regression','vm-api-regression','scheduler-api-regression','legacy-idempotency','legacy-agent-idempotency'):
 value=json.loads((p/(name+'.json')).read_text());assert value['passed'],name
 if 'revision' in value:assert value['revision']==(health['revision'] if name=='api-acceptance' else release['baseline_revision']),name
 checks[name]={'passed':True,'groups':len(value.get('checks',[]))}
accept=json.loads((p/'api-acceptance.json').read_text());assert len(accept['checks'])==6
with sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3') as c:
 assert c.execute('SELECT max(version) FROM schema_version').fetchone()[0]==5
 assert not c.execute('PRAGMA foreign_key_check').fetchall()
 assert c.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
 assert c.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
 assert c.execute('SELECT count(*) FROM memory_documents WHERE namespace_id=?',(accept['namespace_id'],)).fetchone()[0]==0
 assert c.execute('SELECT state FROM agent_sessions WHERE id=?',(accept['session_id'],)).fetchone()[0]=='CLOSED'
 assert c.execute("SELECT count(*) FROM external_calls WHERE status='PENDING'").fetchone()[0]==0
with sqlite3.connect('file:'+str(root/'backups/provider-pre-p45b234.sqlite3')+'?mode=ro',uri=True) as c:
 assert c.execute('PRAGMA quick_check').fetchone()[0]=='ok'
 assert c.execute('SELECT max(version) FROM schema_version').fetchone()[0]==4
assert not CubeAdapter(root='/var/lib/agent-one-lab').list_managed()
assert not VMAdapter().list_managed()
assert not list(Path('/var/lib/libvirt/images/agentone/instances').iterdir())
assert not subprocess.check_output(['docker','ps','-aq','--filter','label=agentone.provider=single-node-p1'],text=True).strip()
assert subprocess.check_output(['systemctl','is-active','agentone-provider-lab','agentone-vm-broker'],text=True).splitlines()==['active','active']
compose=['docker','compose','--project-directory',str(root/'deploy/p1')]
api_id=subprocess.check_output(compose+['ps','-q','api'],text=True).strip();worker_id=subprocess.check_output(compose+['ps','-q','worker'],text=True).strip()
subprocess.run(['docker','exec',api_id,'test','!','-e','/run/secrets/model.json'],check=True)
subprocess.run(['docker','exec',worker_id,'test','-r','/run/secrets/model.json'],check=True)
image_id=subprocess.check_output(['docker','inspect','--format','{{.Image}}',worker_id],text=True).strip()
image_sources=json.loads(subprocess.check_output(['docker','exec',worker_id,'python','-c',"import json,hashlib;from pathlib import Path;r=Path('/app/provider');print(json.dumps({str(p.relative_to(r)):hashlib.sha256(p.read_bytes()).hexdigest() for p in r.rglob('*.py')}))"],text=True))
assert all(hashlib.sha256((root/('validation/p0' if name.startswith('workload/') else 'provider')/name).read_bytes()).hexdigest()==digest for name,digest in image_sources.items())
processes=subprocess.check_output(['docker','top',worker_id,'-eo','pid,args'],text=True)
assert not any(x in processes for x in ('mcp_bridge.py','mcp_server.py','model_bridge.py','<defunct>'))
secret_path=Path('/etc/agent-one-lab/model.json');assert stat.S_IMODE(secret_path.stat().st_mode)==0o440
secret=json.loads(secret_path.read_text())['token'].encode()
for directory in ('provider','docs','examples','evidence/p45b2'):
 for path in (root/directory).rglob('*'):
  if path.is_file() and path.suffix in ('.py','.md','.json','.log','.lock','.txt','.err'):
   assert secret not in path.read_bytes(),'Credential unexpectedly present in public artifacts'
with (root/'dependencies/langgraph-v1.zip').open('rb') as f:bundle=hashlib.file_digest(f,'sha256').hexdigest()
assert bundle==profile('langgraph-v1')['sha256']
assert 'Ran 53 tests' in (p/'baseline-core-tests.log').read_text()
assert 'Ran 55 tests' in (p/'core-tests-final.log').read_text()
assert json.loads((p/'baseline-api-acceptance.json').read_text())['passed']
assert json.loads((p/'mcp-lifecycle-final.json').read_text())['passed']
assert '[quickcheck] OK' in (p/'cube-health-after.txt').read_text()
models=[x for row in accept['combined_evidence'] for x in row['calls'] if x['capability']=='model' and x['status']=='OK']
assert len(models)>=4 and all(x['usage'].get('output_tokens',0)>0 for x in models)
report={'passed':True,'provider':health,'schema_version':5,'provider_image_id':image_id,'source_matches_running_image':True,'checks':checks,'core_tests':55,'validation_scope':release,'all_runtime_resources_released':True,'no_helper_process_residue':True,'model_secret_worker_only':True,'public_artifacts_secret_scan_passed':True,'pre_upgrade_backup_readable':True,'b2_mcp_acceptance':True,'b3_real_model_acceptance':True,'b4_combined_session_acceptance':True,'actual_model':accept['model_evidence']['model'],'combined_real_model_requests':len(models),'combined_usage':{key:sum(x['usage'].get(key,0) for x in models) for key in ('input_tokens','output_tokens','cache_read_input_tokens','cache_creation_input_tokens')},'sdk_version':'2.3.0','protocol_version':accept['mcp_evidence']['first']['protocol_version']}
(p/'final-health.json').write_text(json.dumps(report,indent=2)+'\n')
print('B234_FINAL_HEALTH_PASS',health['revision'])
