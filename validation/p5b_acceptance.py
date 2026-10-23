"""CSV BYO business acceptance; stable request keys, private progress journal, no credential output."""
import base64, hashlib, json, time, urllib.error, urllib.request
from pathlib import Path
ROOT=Path('/opt/agent-one-lab');private=Path('/etc/agent-one-lab');users=json.loads((private/'users.json').read_text())
journal=private/'p5b-operator.json';state=json.loads(journal.read_text());report={'successes':[],'checks':[]}

def save():
 journal.write_text(json.dumps(state));journal.chmod(0o600)

def call(path,body=None,key=None,owner='lab-builder',method=None,expect=200):
 h={'Authorization':'Bearer '+users[owner]['token']}
 if key:h['Idempotency-Key']=key
 if body is not None:h['Content-Type']='application/json'
 req=urllib.request.Request('http://127.0.0.1:18100'+path,data=json.dumps(body).encode() if body is not None else None,headers=h,method=method or ('POST' if body is not None else 'GET'))
 try:
  with urllib.request.urlopen(req,timeout=20) as r:status,data=r.status,r.read()
 except urllib.error.HTTPError as e:status,data=e.code,e.read()
 assert status==expect,(path,status,data[:200])
 return json.loads(data)

def wait(eid):
 for _ in range(300):
  d=call('/api/v1/executions/'+eid)
  if d['state'] in ('SUCCEEDED','FAILED','CANCELED') and all(x['state']=='RELEASED' for x in d['leases']):return d
  time.sleep(.3)
 raise AssertionError('Execution wait deadline')

def step(name,action):
 if name not in state:
  state[name]=action();save()
 return state[name]

def publication():return call('/agentone/v1/publications/'+state['publication']['id'])

def upload(name,text):
 payload=step(name+'-body',lambda:{'expected_workspace_revision':publication()['workspace']['revision'],'csv_text':text})
 result=call('/agentone/v1/publications/'+state['publication']['id']+'/csv',payload,'p5b-'+name)
 assert call('/agentone/v1/publications/'+state['publication']['id']+'/csv',payload,'p5b-'+name)==result
 return result

def invoke(name,kind='vm'):
 body=step(name+'-body',lambda:{'expected_workspace_revision':publication()['workspace']['revision'],'input':{'question':'请使用统计工具分析数值列，生成中文报告，并说明与上次成功记录的变化。'}})
 if kind=='vm':path='/agentone/v1/publications/'+state['publication']['id']+'/executions';body_to_send=body
 else:path='/agentone/v1/service-revisions/'+state['microvm_revision']['id']+'/executions';body_to_send=body|{'session_id':state['publication']['session_id']}
 d=call(path,body_to_send,'p5b-'+name,expect=202)
 assert call(path,body_to_send,'p5b-'+name,expect=202)['id']==d['id']
 return d['id']

def success(name,kind,run,rows,total):
 if name+'-verified' in state:
  report['successes'].append(state[name+'-verified']);return
 eid=step(name,lambda:invoke(name,kind));d=wait(eid);assert d['state']=='SUCCEEDED',(eid,d['state'],d.get('error'))
 a=next(x for x in call('/api/v1/executions/'+eid+'/artifacts') if x['name']=='result.json');r=call('/api/v1/artifacts/'+a['id']+'/download')['result']
 assert r['runs']==run and r['previous_workspace_runs']==run-1 and r['real_model_call']
 assert r['statistics']['rows']==rows and r['statistics']['numeric']['amount']['sum']==total,r['statistics']
 assert any(x['kind']=='local_tool' and x['name']=='summarize_csv' for x in r['trace'])
 assert d['plan']['runtime_kind']==kind
 if run>1:assert r['previous_memory']['runs']==run-1
 w=publication()['workspace'];files={k:base64.b64decode(v) for k,v in w['files'].items()}
 assert set(files)=={'data.csv','stats.json','report.md','history.json'}
 assert hashlib.sha256(files['report.md']).hexdigest()==r['report_sha256']
 assert json.loads(files['history.json'])['runs']==run
 item={'execution_id':eid,'runtime':kind,'runs':run,'rows':rows,'amount_sum':total,'workspace_revision':w['revision'],'previous_memory_runs':r['previous_memory']['runs'] if r['previous_memory'] else None,'local_tool_calls':sum(x['kind']=='local_tool' for x in r['trace']),'real_model_calls':sum(x['kind']=='model' for x in r['trace']),'resources_released':True,'report_sha256':r['report_sha256']}
 state[name+'-verified']=item;save();report['successes'].append(item);print('success',json.dumps(item),flush=True)

source=(ROOT/'examples/csv-report-agent/agent.py').read_bytes()
asset=step('product',lambda:call('/agentone/v1/products',{'name':'CSV 报告助手','source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'stdlib-v1'},'p5b-register',expect=201))
policy={'runtime_kind':'vm','timeout_seconds':180,'memory_operations':['get','put'],'mcp_tools':[],'model':True}
pub=step('publication',lambda:call('/agentone/v1/products/'+asset['id']+'/publications',policy,'p5b-publish',expect=201))
# Independent immutable revision for cross-runtime acceptance; web publication stays pinned to VM.
if 'microvm_revision' not in state:
 c=__import__('sqlite3').connect('/var/lib/agent-one-lab/provider.sqlite3')
 found=c.execute("SELECT id FROM agent_service_revisions WHERE owner='lab-builder' AND version_id=? AND workspace_id=? AND json_extract(config_json,'$.runtime_kind')='microvm'",(asset['version_id'],pub['workspace_id'])).fetchall()
 assert len(found)<=1
 state['microvm_revision']=call('/agentone/v1/service-revisions/'+found[0][0]) if found else call('/agentone/v1/service-revisions',{'version_id':asset['version_id'],'workspace_id':pub['workspace_id'],'runtime_kind':'microvm','required_isolation':'dedicated_kernel','timeout_seconds':180,'memory_binding':{'namespace_id':pub['memory_id'],'operations':['get','put']},'model_binding':{'connection_id':'deepseek-anthropic-v1'}},expect=201)
 save()
first=(ROOT/'examples/csv-report-agent/sample.csv').read_text();second=(ROOT/'examples/csv-report-agent/sample-next.csv').read_text()
step('initial-upload',lambda:upload('initial-upload',first));success('first-vm','vm',1,3,'400')
step('changed-upload',lambda:upload('changed-upload',second));success('second-microvm','microvm',2,4,'450')
step('invalid-upload',lambda:upload('invalid-upload','a,b\n1\n'))
bad=step('invalid-run',lambda:invoke('invalid-run'));failed=wait(bad);assert failed['state']=='FAILED'
if not state.get('invalid-verified'):
 assert publication()['workspace']['revision']==state['invalid-upload']['revision']
 assert json.loads(base64.b64decode(publication()['workspace']['files']['history.json']))['runs']==2
 state['invalid-verified']=True;save()
report['checks'].append({'invalid_csv':'FAILED','execution_id':bad,'workspace_not_committed':True})
step('repair-upload',lambda:upload('repair-upload',second))
cancel=step('cancel-run',lambda:invoke('cancel-run'))
if 'cancel-sent' not in state:
 for _ in range(300):
  d=call('/api/v1/executions/'+cancel)
  if d['state']=='RUNNING':break
  assert d['state'] not in ('SUCCEEDED','FAILED'),('Missed cancellation window',cancel,d['state'])
  time.sleep(.1)
 call('/agentone/v1/publications/'+pub['id']+'/executions/'+cancel+'/cancel',{});state['cancel-sent']=True;save()
d=wait(cancel);assert d['state']=='CANCELED'
if not state.get('cancel-verified'):
 assert publication()['workspace']['revision']==state['repair-upload']['revision']
 state['cancel-verified']=True;save()
report['checks'].append({'cancel':'CANCELED','execution_id':cancel,'workspace_not_committed':True,'resources_released':True})
success('recovery-vm','vm',3,4,'450')
call('/agentone/v1/publications/'+pub['id'],owner='user-b',expect=404)
call('/agentone/v1/publications/'+pub['id']+'/csv',{'expected_workspace_revision':0,'csv_text':first},'p5b-no-grant',owner='user-b',expect=403)
report['checks'].append({'foreign_owner_read':'denied','workspace_write_without_grant':'denied'})
report.update({'product_id':asset['id'],'version_id':asset['version_id'],'source_sha256':asset['sha256'],'publication_id':pub['id'],'microvm_revision_id':state['microvm_revision']['id'],'same_workspace':pub['workspace_id'],'same_memory':pub['memory_id'],'same_session':pub['session_id'],'published_runtime':'vm','customer_production_code_tested':False})
(ROOT/'evidence/p5b/acceptance.json').write_text(json.dumps(report,ensure_ascii=False,indent=2));print('ACCEPTANCE PASSED',flush=True)
