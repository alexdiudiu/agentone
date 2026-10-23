"""Authorized lab-builder-only validation. Fixed keys replay mutations safely on resume."""
import base64,hashlib,json,time,urllib.error,urllib.request
from pathlib import Path
ROOT=Path('/opt/agent-one-lab');users=json.loads(Path('/etc/agent-one-lab/users.json').read_text())

def call(path,body=None,key=None,owner='lab-builder',method=None,expect=200):
 headers={'Authorization':'Bearer '+users[owner]['token']}
 if key:headers['Idempotency-Key']=key
 if body is not None:headers['Content-Type']='application/json'
 req=urllib.request.Request('http://127.0.0.1:18100'+path,data=json.dumps(body).encode() if body is not None else None,headers=headers,method=method or ('POST' if body is not None else 'GET'))
 try:
  with urllib.request.urlopen(req,timeout=20) as r:status,data=r.status,r.read()
 except urllib.error.HTTPError as e:status,data=e.code,e.read()
 assert status==expect,(path,status,data[:200])
 return json.loads(data)

def wait(eid):
 for _ in range(240):
  d=call('/api/v1/executions/'+eid)
  if d['state'] in ('SUCCEEDED','FAILED','CANCELED') and all(x['state']=='RELEASED' for x in d['leases']):return d
  time.sleep(1)
 raise AssertionError('Validation deadline exceeded')

source=(ROOT/'console/templates/langgraph-v1.py').read_bytes()
payload={'name':'My LangGraph · P5A2 validation','source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'langgraph-v1'}
a=call('/agentone/v1/products',payload,'p5a2-model-register',expect=201)
assert call('/agentone/v1/products',payload,'p5a2-model-register',expect=201)==a
call('/agentone/v1/products',payload|{'name':'conflicting'},'p5a2-model-register',expect=409)
policy={'runtime_kind':'vm','timeout_seconds':180,'memory_operations':['get','put'],'mcp_tools':['runtime_info'],'model':True}
p=call('/agentone/v1/products/'+a['id']+'/publications',policy,'p5a2-model-publish',expect=201)
assert call('/agentone/v1/products/'+a['id']+'/publications',policy,'p5a2-model-publish',expect=201)==p
call('/agentone/v1/products/'+a['id']+'/publications',policy|{'runtime_kind':'container'},'p5a2-no-trust',expect=422)
call('/agentone/v1/publications/'+p['id'],owner='user-b',expect=404)
call('/agentone/v1/products',payload,'p5a2-no-register',owner='user-b',expect=403)
results=[]
for i in range(2):
 body={'expected_workspace_revision':i,'input':{'kind':'vm','question':'请通过工具确认当前内存规格和网络隔离，简要回答。'}}
 path='/agentone/v1/publications/'+p['id']+'/executions'
 d=call(path,body,'p5a2-model-run-'+str(i),expect=202)
 assert call(path,body,'p5a2-model-run-'+str(i),expect=202)['id']==d['id']
 d=wait(d['id']);assert d['state']=='SUCCEEDED',(d['id'],d['state'],d.get('error'))
 artifacts=call('/api/v1/executions/'+d['id']+'/artifacts')
 artifact=next(x for x in artifacts if x['name']=='result.json')
 result=call('/api/v1/artifacts/'+artifact['id']+'/download')['result']
 assert result['runs']==i+1 and result['previous_workspace_runs']==i and result['real_model_call']
 assert (result['previous_memory'] is None) if i==0 else result['previous_memory']['runs']==i
 events=call('/api/v1/executions/'+d['id']+'/events')
 calls=[json.loads(x['detail']) for x in events if x['kind']=='CAPABILITY_CALL']
 assert any(x['op']=='mcp.call' and x['status']=='OK' for x in calls)
 assert sum(x['op']=='model.call' and x['status']=='OK' for x in calls)>=2
 results.append({'execution_id':d['id'],'runtime':'vm','runs':result['runs'],'previous_workspace_runs':result['previous_workspace_runs'],'real_model_call':True,'capability_calls':len(calls),'resources_released':True})
final=call('/agentone/v1/publications/'+p['id'])
assert final['workspace']['revision']==2 and final['memory']['document_count']==1 and len(final['executions'])==2
report={'owner':'lab-builder','product_id':a['id'],'publication_id':p['id'],'source_sha256':a['sha256'],'groups':['register-replay-conflict','publication-replay','unreviewed-container-denied','foreign-owner-denied','ungranted-registration-denied','two-real-model-mcp-vm-runs','workspace-memory-continuity','resources-released'],'runs':results,'workspace_revision':2}
(ROOT/'evidence/p5a2/acceptance.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
print(json.dumps(report,ensure_ascii=False),flush=True)
