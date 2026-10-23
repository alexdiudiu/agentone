"""P6 production integration, dedicated owner/receipts. Never reset historical demo state."""
import base64,concurrent.futures,hashlib,json,subprocess,time,urllib.error,urllib.request
from pathlib import Path
ROOT=Path('/opt/agent-one-lab');PRIVATE=Path('/etc/agent-one-lab');users=json.loads((PRIVATE/'users.json').read_text());journal=PRIVATE/'p6-operator.json';state=json.loads(journal.read_text());report={'checks':[]}

def save():journal.write_text(json.dumps(state));journal.chmod(0o600)
def step(name,action):
 if name not in state:state[name]=action();save()
 return state[name]
def call(path,body=None,key=None,owner='p6-check',expect=200,raw=False):
 h={'Authorization':'Bearer '+users[owner]['token']}
 if key:h['Idempotency-Key']=key
 if body is not None:h['Content-Type']='application/json'
 req=urllib.request.Request('http://127.0.0.1:18100'+path,data=json.dumps(body).encode() if body is not None else None,headers=h,method='POST' if body is not None else 'GET')
 try:
  with urllib.request.urlopen(req,timeout=20) as r:status,data=r.status,r.read()
 except urllib.error.HTTPError as e:status,data=e.code,e.read()
 assert status==expect,(path,status,data[:120]);return data if raw else json.loads(data)
def wait(eid,target=None):
 for _ in range(800):
  d=call('/api/v1/executions/'+eid)
  if target and d['state']==target:return d
  if d['state'] in ('SUCCEEDED','FAILED','CANCELED') and all(x['state']=='RELEASED' for x in d['leases']):
   assert not target,(eid,target,d['state']);return d
  time.sleep(.2)
 raise AssertionError(('execution deadline',eid))
def create(name,kind='container',delay=0,timeout=60):return step(name,lambda:call('/api/v1/executions',{'runtime_kind':kind,'startup_delay_seconds':delay,'timeout_seconds':timeout},'p6-'+name,expect=202)['id'])
def check(name,value):report['checks'].append({'name':name,'passed':True,**value});print('PASS',name,flush=True)

hashes={}
for kind in ('container','microvm','vm'):
 eid=create('standard-'+kind,kind);d=wait(eid);assert d['state']=='SUCCEEDED',d.get('error')
 items=call('/api/v1/executions/'+eid+'/artifacts');hashes[kind]={x['name']:x['sha256'] for x in items};assert len(items)==2
 for a in items:assert hashlib.sha256(call('/api/v1/artifacts/'+a['id']+'/download',raw=True)).hexdigest()==a['sha256']
 check('common_workload_'+kind,{'execution_id':eid,'runtime':d['plan']['runtime_kind'],'resources_released':True})
assert hashes['container']==hashes['microvm']==hashes['vm'];check('three_runtime_artifact_bytes_equal',{'artifacts':hashes['vm']})
if 'idem-verified' not in state:
 payload={'runtime_kind':'container','startup_delay_seconds':0,'timeout_seconds':60}
 with concurrent.futures.ThreadPoolExecutor(4) as pool:ids=list(pool.map(lambda _:call('/api/v1/executions',payload,'p6-concurrent',expect=202)['id'],range(4)))
 assert len(set(ids))==1;assert wait(ids[0])['state']=='SUCCEEDED';state['idem-verified']={'execution_id':ids[0],'responses':len(ids)};save()
check('concurrent_idempotency',state['idem-verified'])
if 'queue-verified' not in state:
 hold=create('queue-hold',delay=30);wait(hold,'RUNNING');queued=create('queue-waiting','vm')
 d=call('/api/v1/executions/'+queued);assert d['state']=='QUEUED' and not d['leases']
 cap=call('/api/v1/admin/capacity',owner='admin');assert cap['reserved']['active']==1
 call('/api/v1/executions/'+queued+'/cancel',{});assert wait(queued)['state']=='CANCELED'
 call('/api/v1/executions/'+hold+'/cancel',{});assert wait(hold)['state']=='CANCELED'
 state['queue-verified']={'running_execution':hold,'queued_execution':queued,'reserved_active':1,'queued_leases':0};save()
check('capacity_queue_cancel',state['queue-verified'])
eid=create('task-timeout',delay=10,timeout=1);d=wait(eid);assert d['state']=='FAILED' and d['error']=='EXECUTION_TIMEOUT';check('real_job_timeout',{'execution_id':eid,'error':d['error']})
if 'worker-restart-verified' not in state:
 eid=create('worker-interrupted',delay=30);d=call('/api/v1/executions/'+eid)
 if d['state'] not in ('SUCCEEDED','FAILED','CANCELED'):
  wait(eid,'RUNNING');subprocess.run(['docker','kill','--signal','KILL','agentone-provider-lab-worker-1'],check=True,capture_output=True)
  subprocess.run(['docker','start','agentone-provider-lab-worker-1'],check=True,capture_output=True)
 d=wait(eid);assert d['state']=='FAILED' and d['error']=='WORKER_RESTARTED',(eid,d['state'],d.get('error'))
 state['worker-restart-verified']={'execution_id':eid,'state':d['state'],'error':d['error'],'all_leases_released':True,'trigger':'explicit docker kill followed by operator docker start'};save()
check('explicit_worker_kill_manual_start_recovery',state['worker-restart-verified'])
if 'worker-auto-crash-verified' not in state:
 import os,signal
 eid=create('worker-process-crash',delay=30);d=call('/api/v1/executions/'+eid)
 if d['state'] not in ('SUCCEEDED','FAILED','CANCELED'):
  wait(eid,'RUNNING')
  info=json.loads(subprocess.check_output(['docker','inspect','agentone-provider-lab-worker-1']))[0]
  assert info['State']['Running'] and info['Config']['Image']=='agentone-provider-lab:c784517937ae158b' and info['State']['Pid']>1
  before=info['RestartCount'];os.kill(info['State']['Pid'],signal.SIGKILL)
  d=wait(eid)
  after=json.loads(subprocess.check_output(['docker','inspect','agentone-provider-lab-worker-1']))[0]['RestartCount'];assert after>before
 else:
  d=wait(eid);before=0;after=json.loads(subprocess.check_output(['docker','inspect','agentone-provider-lab-worker-1']))[0]['RestartCount'];assert after>0
 assert d['state']=='FAILED' and d['error']=='WORKER_RESTARTED'
 state['worker-auto-crash-verified']={'execution_id':eid,'error':d['error'],'all_leases_released':True,'trigger':'SIGKILL verified host PID; Docker on-failure restart','restart_count_after':after};save()
check('actual_worker_process_crash_automatic_restart',state['worker-auto-crash-verified'])
source=(ROOT/'examples/csv-report-agent/agent.py').read_bytes()
a=step('product',lambda:call('/agentone/v1/products',{'name':'P6 CSV恢复验收','source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'stdlib-v1'},'p6-register',expect=201))
pub=step('publication',lambda:call('/agentone/v1/products/'+a['id']+'/publications',{'runtime_kind':'vm','timeout_seconds':180,'memory_operations':['get','put'],'mcp_tools':[],'model':True},'p6-publish',expect=201))
upload=step('csv-upload',lambda:call('/agentone/v1/publications/'+pub['id']+'/csv',{'expected_workspace_revision':0,'csv_text':(ROOT/'examples/csv-report-agent/sample.csv').read_text()},'p6-upload'))
body={'expected_workspace_revision':upload['revision'],'input':{'question':'请调用统计工具生成简短中文报告。'}}
eid=step('business-run',lambda:call('/agentone/v1/publications/'+pub['id']+'/executions',body,'p6-business',expect=202)['id']);assert wait(eid)['state']=='SUCCEEDED'
a=next(x for x in call('/api/v1/executions/'+eid+'/artifacts') if x['name']=='result.json');r=call('/api/v1/artifacts/'+a['id']+'/download')['result'];assert r['runs']==1 and r['statistics']['numeric']['amount']['sum']=='400' and r['real_model_call']
assert any(x['kind']=='local_tool' for x in r['trace']);w=call('/agentone/v1/publications/'+pub['id'])['workspace'];assert hashlib.sha256(base64.b64decode(w['files']['report.md'])).hexdigest()==r['report_sha256']
check('registration_publication_upload_real_model_tool_state_report',{'execution_id':eid,'publication_id':pub['id'],'workspace_revision':w['revision'],'runs':1,'amount_sum':'400','report_sha256':r['report_sha256']})
call('/agentone/v1/publications/'+pub['id'],owner='user-b',expect=404)
call('/api/v1/executions/'+eid,owner='user-b',expect=404);check('foreign_owner_denied',{})
report['passed']=True;report['owner']='p6-check';report['product_id']=state['product']['id'];report['publication_id']=pub['id'];(ROOT/'evidence/p6/integration.json').write_text(json.dumps(report,ensure_ascii=False,indent=2));print('INTEGRATION PASSED',flush=True)
