"""Read-only operator audit; exports only public results, never database/credentials."""
import base64,http.cookiejar,json,sqlite3,subprocess,time,urllib.error,urllib.request
from pathlib import Path
root=Path('/opt/agent-one-lab');c=json.loads(Path('/etc/agent-one-lab/console.json').read_text());users=json.loads(Path('/etc/agent-one-lab/users.json').read_text())
def get(p):
 r=urllib.request.Request('http://127.0.0.1:18100'+p,headers={'Authorization':'Bearer '+users['user-a']['token']})
 return json.load(urllib.request.urlopen(r,timeout=15))
s=get('/agentone/v1/sessions/'+c['session_id']);w=get('/agentone/v1/workspaces/'+c['workspace_id']);m=get('/agentone/v1/memory-namespaces/'+c['memory_id'])
rows=[]
for e in s['executions']:
 d=get('/api/v1/executions/'+e['id']);events=get('/api/v1/executions/'+e['id']+'/events');result=None
 for a in get('/api/v1/executions/'+e['id']+'/artifacts'):
  if a['name']=='result.json':result=get('/api/v1/artifacts/'+a['id']+'/download').get('result')
 rows.append({'id':e['id'],'state':d['state'],'error':d['error'],'runtime':d['plan']['runtime_kind'],'seconds':round(d['updated_at']-d['created_at'],2),'leases':[x['state'] for x in d['leases']],'capability_calls':[json.loads(x['detail']) for x in events if x['kind']=='CAPABILITY_CALL'],'result':result})
model=json.loads(Path('/etc/agent-one-lab/model.json').read_text());secrets_to_check=[x['token'] for x in users.values()]
secrets_to_check += [v for k,v in model.items() if 'token' in k.lower() or 'key' in k.lower()]
public_files=list((root/'console').rglob('*.py'))+list((root/'console/static').glob('*'))
leaked=any(isinstance(secret,str) and len(secret)>12 and secret.encode() in p.read_bytes() for secret in secrets_to_check for p in public_files)
conn=sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3')
active=conn.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]
counts={t:conn.execute('SELECT count(*) FROM '+t+' WHERE owner=?',('user-a',)).fetchone()[0] for t in ('agent_assets','agent_service_revisions')}
config_image=json.loads(subprocess.check_output(['docker','inspect','agentone-console-lab-console-1']))[0]
worker=json.loads(subprocess.check_output(['docker','inspect','agentone-provider-lab-worker-1']))[0]
report={'date':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),'health':get('/health'),'schema':conn.execute('SELECT max(version) FROM schema_version').fetchone()[0], 'console_image_id':config_image['Image'],'console_user':config_image['Config']['User'],'console_read_only':config_image['HostConfig']['ReadonlyRootfs'],'console_mount_destinations':[x['Destination'] for x in config_image['Mounts']],'worker_cpu_limit':worker['HostConfig']['NanoCpus']/1e9,'active_leases':active,'user_a_counts':counts,'static_credentials_absent':not leaked,'session_id':c['session_id'],'source_sha':c['source_sha'],'workspace':{'revision':w['revision'],'busy':w['busy'],'value':json.loads(base64.b64decode(w['files']['combined.json'])) if 'combined.json' in w['files'] else {}},'memory':{k:m[k] for k in ('document_count','bytes')},'executions':rows}
# Verify actual same-owner/outside-preset execution and sanitized BFF response.
jar=http.cookiejar.CookieJar();client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar));origin='http://192.168.12.215:18180'
login=urllib.request.Request(origin+'/console/api/login',headers={'Origin':origin,'Content-Type':'application/json','X-Console-Request':'1'},data=json.dumps({'code':Path('/etc/agent-one-lab/console-access-code').read_text().strip()}).encode())
client.open(login,timeout=10).close()
response_data=client.open(origin+'/console/api/state',timeout=10).read()
for e in s['executions']:
 response_data+=client.open(origin+'/console/api/executions/'+e['id'],timeout=10).read()
report['response_credentials_absent']=not any(isinstance(x,str) and len(x)>12 and x.encode() in response_data for x in secrets_to_check)
outside=conn.execute("SELECT id FROM infra_executions WHERE user_id='user-a' AND coalesce(json_extract(request_json,'$._agent.session_id'),'')!=? LIMIT 1",(c['session_id'],)).fetchone()[0]
try:
 client.open(origin+'/console/api/executions/'+outside,timeout=10);report['same_owner_outside_preset_denied']=False
except urllib.error.HTTPError as error:report['same_owner_outside_preset_denied']=error.code==404
logout=urllib.request.Request(origin+'/console/api/logout',headers={'Origin':origin,'Content-Type':'application/json','X-Console-Request':'1'},data=b'{}');client.open(logout,timeout=10).close()
sandboxes=json.load(urllib.request.urlopen('http://127.0.0.1:3000/sandboxes',timeout=10))
report['managed_cube_sandboxes']=len([x for x in sandboxes if x.get('metadata',{}).get('agentone.provider')=='agentone-single-node-p2'])
processes=subprocess.check_output(['ps','-eo','comm']).decode().splitlines()
report['guest_hypervisor_processes']=[x for x in processes if x.startswith(('qemu','firecracker'))]
report['worker_process_table']=subprocess.check_output(['docker','top','agentone-provider-lab-worker-1','-eo','pid,stat,comm']).decode().splitlines()
report['provider_image_unchanged']=worker['Image']=='sha256:6bab30a64d91362af2b60ea0c92c1141d63d32c610f51e7822ebb7f3c6c932ae'
assert not leaked and report['response_credentials_absent'] and report['same_owner_outside_preset_denied']
assert report['managed_cube_sandboxes']==0 and not report['guest_hypervisor_processes'] and len(report['worker_process_table'])==2 and report['active_leases']==0 and report['schema']==5
(root/'evidence/p5a1-final.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
print(json.dumps({k:report[k] for k in ('health','active_leases','static_credentials_absent','workspace','worker_cpu_limit')},ensure_ascii=False))
