"""Read-only operator health/resource/secret audit, except transient BFF login."""
import hashlib,http.cookiejar,json,os,sqlite3,subprocess,time,urllib.error,urllib.request
from pathlib import Path
root=Path('/opt/agent-one-lab');c=json.loads(Path('/etc/agent-one-lab/console.json').read_text());j=json.loads(Path('/etc/agent-one-lab/p5a11-operator.json').read_text());users=json.loads(Path('/etc/agent-one-lab/users.json').read_text());acceptance=json.loads((root/'evidence/p5a11-acceptance.json').read_text())
assert acceptance['passed']
def container(name):return json.loads(subprocess.check_output(['docker','inspect',name]))[0]
api=container('agentone-provider-lab-api-1');worker=container('agentone-provider-lab-worker-1');console=container('agentone-console-lab-console-1')
with urllib.request.urlopen('http://127.0.0.1:18100/health') as response:health=json.load(response)
con=sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True)
active=con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]
nonterminal=con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]
cube=json.load(urllib.request.urlopen('http://127.0.0.1:3000/sandboxes'));managed_cube=[x for x in cube if x.get('metadata',{}).get('agentone.provider')=='agentone-single-node-p2']
processes=subprocess.check_output(['ps','-eo','comm']).decode().splitlines();hypervisors=[x for x in processes if x.startswith(('qemu','firecracker'))]
managed_containers=subprocess.check_output(['docker','ps','-aq','--filter','label=agentone.managed=true']).decode().split()
worker_processes=subprocess.check_output(['docker','top','agentone-provider-lab-worker-1','-eo','pid,stat,comm']).decode().splitlines()
mounts={name:{x['Destination']:x for x in info['Mounts']} for name,info in [('api',api),('worker',worker),('console',console)]}
assert '/run/container-trust' in mounts['api'] and '/run/container-trust' in mounts['worker']
assert not mounts['api']['/run/container-trust']['RW'] and not mounts['worker']['/run/container-trust']['RW']
assert '/run/secrets/model.json' in mounts['worker'] and all('/run/secrets/model.json' not in mounts[x] for x in ('api','console'))
assert not set(mounts['console']) & {'/data','/var/run/docker.sock','/run/agentone-vm','/run/container-trust'}
policy_path=Path('/etc/agent-one-lab/container-trust/catalog.json');policy=json.loads(policy_path.read_text());assert policy['approvals']==[j['preset_approval']]
backup=sqlite3.connect('file:'+j['backup']+'?mode=ro',uri=True);backup_ok=backup.execute('PRAGMA quick_check').fetchone()[0]=='ok'
model=json.loads(Path('/etc/agent-one-lab/model.json').read_text());secrets_to_check=[x['token'] for x in users.values()]+[v for k,v in model.items() if 'key' in k.lower() or 'token' in k.lower()]
files=list((root/'provider').glob('*.py'))+list((root/'console').rglob('*.py'))+list((root/'console/static').glob('*'))+list((root/'deploy/p5a11').glob('*.py'))+[root/'evidence/p5a11-acceptance.json']
assert not any(isinstance(s,str) and len(s)>12 and s.encode() in p.read_bytes() for s in secrets_to_check for p in files)
origin='http://192.168.12.215:18180';jar=http.cookiejar.CookieJar();client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
def bff(path,body=None):
 req=urllib.request.Request(origin+'/console/api'+path,headers={'Origin':origin,'Content-Type':'application/json','X-Console-Request':'1'},data=json.dumps(body).encode() if body is not None else None)
 with client.open(req,timeout=15) as response:return response.read()
bff('/login',{'code':Path('/etc/agent-one-lab/console-access-code').read_text().strip()})
public=bff('/state')
for execution in acceptance['real_agent_executions']:public+=bff('/executions/'+execution['id'])
assert not any(isinstance(s,str) and len(s)>12 and s.encode() in public for s in secrets_to_check)
try:bff('/executions/'+acceptance['fixture_executions'][0]);raise AssertionError('scope escaped')
except urllib.error.HTTPError as error:assert error.code==404
bff('/logout',{})
code="import hashlib,pathlib;h=hashlib.sha256();[(h.update(p.name.encode()+b'\\0'+p.read_bytes())) for p in sorted(pathlib.Path('/app/provider').glob('*.py'))];print(h.hexdigest()[:16])"
running_hash=subprocess.check_output(['docker','exec','agentone-provider-lab-worker-1','python','-c',code]).decode().strip();expected=(root/'build/p5a11-revision').read_text().strip();assert running_hash==expected==health['revision']
counts={table:con.execute('SELECT count(*) FROM '+table+' WHERE owner=?',('user-a',)).fetchone()[0] for table in ('agent_assets','agent_service_revisions')}
workspace=con.execute('SELECT revision FROM agent_workspaces WHERE id=?',(c['workspace_id'],)).fetchone()[0]
report={'passed':True,'date':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),'health':health,'schema':con.execute('SELECT max(version) FROM schema_version').fetchone()[0], 'provider_image_id':worker['Image'],'console_image_id':console['Image'],'running_source_matches':True,'active_leases':active,'nonterminal_executions':nonterminal,'managed_container_count':len(managed_containers),'managed_cube_count':len(managed_cube),'hypervisors':hypervisors,'worker_process_table':worker_processes,'model_secret_worker_only':True,'container_policy_api_worker_read_only':True,'container_policy_only_production_version':True,'container_policy_mode':oct(policy_path.stat().st_mode & 0o777),'console_has_no_control_or_secret_mounts':True,'static_and_actual_bff_response_credentials_absent':True,'cross_session_execution_denied':True,'existing_access_code_valid':True,'backup':{'path':j['backup'],'mode':oct(Path(j['backup']).stat().st_mode & 0o777),'quick_check':backup_ok},'user_a_counts':counts,'workspace_revision':workspace,'fixture_workspace_state':con.execute('SELECT state FROM agent_workspaces WHERE id=?',(j['test_workspace'],)).fetchone()[0],'fixture_memory_state':con.execute('SELECT state FROM memory_namespaces WHERE id=?',(j['test_memory'],)).fetchone()[0],'real_model_calls':sum(x['node']=='model' for e in acceptance['real_agent_executions'] for x in e['result']['trace'])}
assert health['version']=='0.9.0' and report['schema']==5 and backup_ok
assert active==nonterminal==len(managed_containers)==len(managed_cube)==len(hypervisors)==0 and len(worker_processes)==2
assert counts=={'agent_assets':8,'agent_service_revisions':31}
assert report['fixture_workspace_state']==report['fixture_memory_state']=='DELETED'
(root/'evidence/p5a11-final.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
print(json.dumps(report,ensure_ascii=False,indent=2))
