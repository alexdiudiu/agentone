"""Authorized server-only real Docker/BYO acceptance, small real model calls."""
import base64,json,os,sqlite3,sys,time,uuid
from pathlib import Path
import p1_acceptance as p1
P='/agentone/v1';ROOT=p1.ROOT;J=json.loads(Path('/etc/agent-one-lab/p5a11-operator.json').read_text());C=json.loads(Path('/etc/agent-one-lab/console.json').read_text())
POL=Path('/etc/agent-one-lab/container-trust/catalog.json');R={'checks':[],'fixture_executions':[],'real_agent_executions':[]};RUN=uuid.uuid4().hex[:10]
def api(method,path,body=None,uid='user-b',key=None,expected=200):return p1.api(method,path,body,uid,key,expected)
def check(name):R['checks'].append(name);print('PASS',name,flush=True)
def policy(test):
 entries=[J['preset_approval']]+([J['test_approval']] if test else [])
 tmp=POL.with_suffix('.tmp');tmp.write_text(json.dumps({'version':1,'approvals':entries}));os.chown(tmp,0,10001);os.chmod(tmp,0o440);tmp.replace(POL)
def wait(eid,uid='user-b',state=None,timeout=240):
 until=time.monotonic()+timeout
 while time.monotonic()<until:
  d=api('GET','/api/v1/executions/'+eid,uid=uid)
  if state is not None and d['state']==state:return d
  if state is None and d['state'] in ('SUCCEEDED','FAILED','CANCELED') and all(x['state']=='RELEASED' for x in d['leases']):return d
  if state and d['state'] in ('SUCCEEDED','FAILED','CANCELED'):raise AssertionError(('early terminal',d['state'],d['error']))
  time.sleep(.2)
 raise AssertionError(('wait timed out',eid,d['state'],d['error']))
def events(eid,uid='user-b'):return api('GET','/api/v1/executions/'+eid+'/events',uid=uid)
def capability(eid):
 until=time.monotonic()+20
 while time.monotonic()<until:
  if any(e['kind']=='CAPABILITY_CALL' for e in events(eid)):return
  time.sleep(.15)
 raise AssertionError('Expected first capability request')
def result(eid,uid='user-b'):
 for a in api('GET','/api/v1/executions/'+eid+'/artifacts',uid=uid):
  if a['name']=='result.json':return json.loads(p1.api('GET','/api/v1/artifacts/'+a['id']+'/download',uid=uid,binary=True))
 raise AssertionError('Missing result artifact')
def fixture(mode='ok',timeout=False,key=None,expected=202):
 rev=api('GET',P+'/workspaces/'+J['test_workspace'])['revision'];body={'expected_workspace_revision':rev,'input':{'mode':mode}}
 ref=J['test_timeout_revision'] if timeout else J['test_revision']
 d=api('POST',P+'/service-revisions/'+ref+'/executions',body,key=key or 'p5a11-'+RUN+'-'+uuid.uuid4().hex,expected=expected)
 if expected==202:R['fixture_executions'].append(d['id'])
 return d,body,ref

def main():
 policy(True)
 fixture_base=api('GET',P+'/workspaces/'+J['test_workspace'])['revision'];R['fixture_base_revision']=fixture_base
 body={'version_id':J['test_version'],'workspace_id':J['test_workspace'],'runtime_kind':'container','required_isolation':'any','timeout_seconds':30}
 api('POST',P+'/service-revisions',{**body,'trusted':True},expected=422)
 api('POST',P+'/service-revisions',{**body,'_container_approval':J['test_approval']},expected=422)
 api('POST',P+'/service-revisions',{**body,'required_isolation':'dedicated_kernel'},expected=422)
 api('POST',P+'/service-revisions',{**body,'runtime_kind':'auto'},expected=422)
 api('POST',P+'/service-revisions',body,uid='user-a',expected=404)
 with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as con:
  untrusted=con.execute("SELECT id FROM agent_versions WHERE owner='user-b' AND id!=? LIMIT 1",(J['test_version'],)).fetchone()[0]
 api('POST',P+'/service-revisions',{**body,'version_id':untrusted},expected=422)
 check('api_unapproved_version_owner_spoof_and_kernel_policy_denied')
 key='p5a11-'+RUN+'-stable';d,original,ref=fixture(key=key);eid=d['id'];done=wait(eid);assert done['state']=='SUCCEEDED',done['error'];value=result(eid)['result']
 assert value['uid']==65532 and value['network_denied'] and not any(value['secret_paths_present'].values()),value
 evidence=next(json.loads(e['detail']) for e in events(eid) if e['kind']=='BACKEND_EVIDENCE')
 assert evidence['isolation']=='shared_kernel' and evidence['read_only'] and evidence['bind_mounts']==0 and evidence['network']=='none'
 assert evidence['memory_mb']==512 and evidence['cpu']==1 and evidence['pids_limit']==64 and 'ALL' in evidence['cap_drop']
 assert 'size=128m' in evidence['tmpfs']['/workspace']
 R['container_boundary']={'actual':value,'inspect':evidence};check('real_container_byo_memory_workspace_and_guest_safety')
 d,_,_=fixture('fail');done=wait(d['id']);assert done['state']=='FAILED' and done['error']=='JOB_EXIT_NONZERO',done['error']
 d,_,_=fixture('hold',timeout=True);done=wait(d['id']);assert done['state']=='FAILED' and done['error']=='EXECUTION_TIMEOUT',done['error']
 d,_,_=fixture('hold');capability(d['id']);api('POST','/api/v1/executions/'+d['id']+'/cancel',{});assert wait(d['id'])['state']=='CANCELED'
 assert api('GET',P+'/workspaces/'+J['test_workspace'])['revision']==fixture_base+1
 check('agent_failure_timeout_cancel_no_workspace_commit_and_release')
 d,_,_=fixture('hold');capability(d['id']);policy(False);done=wait(d['id']);assert done['state']=='FAILED' and done['error']=='CONTAINER_TRUST_REVOKED',done['error']
 assert api('POST',P+'/service-revisions/'+ref+'/executions',original,key=key,expected=202)['id']==eid
 fixture(expected=422)
 check('atomic_policy_revocation_running_new_submit_and_old_idempotency')
 policy(True)
 csv=api('POST','/api/v1/executions',{'runtime_kind':'container','startup_delay_seconds':6,'timeout_seconds':30},uid='user-a',key='p5a11-'+RUN+'-csv',expected=202)['id'];R['csv_execution']=csv
 wait(csv,uid='user-a',state='RUNNING')
 queued,_,_=fixture();assert queued['state']=='QUEUED';policy(False)
 assert wait(csv,uid='user-a')['state']=='SUCCEEDED'
 done=wait(queued['id']);assert done['error']=='CONTAINER_TRUST_REVOKED' and not done['leases']
 policy(True);d,_,_=fixture();assert wait(d['id'])['state']=='SUCCEEDED'
 assert api('GET',P+'/workspaces/'+J['test_workspace'])['revision']==fixture_base+2
 check('queue_revalidation_csv_compatibility_and_trusted_agent_recovery')
 real_agents_and_cleanup()
 R['passed']=True

def real_agents_and_cleanup():
 ws=api('GET',P+'/workspaces/'+C['workspace_id'],uid='user-a');state=json.loads(base64.b64decode(ws['files']['combined.json']));base=ws['revision'];R['console_base_revision']=base
 previous=dict(state)
 for index,kind in enumerate(('container','vm','microvm')):
  payload={'session_id':C['session_id'],'expected_workspace_revision':base+index,'input':{'kind':kind,'question':'请查询当前环境，简短说明内存规格和网络隔离方式。'}}
  row=api('POST',P+'/service-revisions/'+C['revisions'][kind]+'/executions',payload,uid='user-a',key='p5a11-'+RUN+'-'+kind,expected=202)
  R['real_agent_executions'].append({'id':row['id'],'kind':kind})
  done=wait(row['id'],uid='user-a',timeout=300);assert done['state']=='SUCCEEDED', (kind,done['error'])
  item=result(row['id'],uid='user-a');value=item['result'];assert value['real_model_call'] and value['framework']=='langgraph' and value['previous_workspace_runs']==previous['runs']
  assert value['previous_memory']==previous and value['runs']==previous['runs']+1,(kind,value)
  trace=value['trace'];assert any(x['node']=='tool' and x['arguments']=={'kind':kind} for x in trace)
  assert len([x for x in trace if x['node']=='model' and x['real_model_call']])>=2
  assert item['version_sha256']==C['source_sha']
  calls=[json.loads(e['detail']) for e in events(row['id'],uid='user-a') if e['kind']=='CAPABILITY_CALL'];assert set(x['capability'] for x in calls)=={'memory','mcp','model'}
  R['real_agent_executions'][-1].update({'result':value,'calls':calls,'seconds':round(done['updated_at']-done['created_at'],2),'dependency_sha256':item['dependency_sha256'],'source_sha256':item['version_sha256']})
  previous={'runs':value['runs'],'last_kind':kind};print('REAL_AGENT_PASS',kind,flush=True)
  check('same_langgraph_real_model_mcp_memory_workspace_session_'+kind)
 R['console_final_revision']=api('GET',P+'/workspaces/'+C['workspace_id'],uid='user-a')['revision'];assert R['console_final_revision']==base+3
 policy(False);api('DELETE',P+'/memory-namespaces/'+J['test_memory']);api('DELETE',P+'/workspaces/'+J['test_workspace'])
 check('test_approval_revoked_and_test_contents_deleted_production_state_retained')

if __name__=='__main__':
 try:
  ready_by=time.monotonic()+30
  while True:
   try:
    health=api('GET','/health',uid=None)
    assert health['version']=='0.9.0' and health.get('worker_heartbeat_age') is not None and health['worker_heartbeat_age']<5
    break
   except (OSError,AssertionError,ValueError):
    if time.monotonic()>ready_by:raise
    time.sleep(.25)
  if '--real-agent-only' in sys.argv:
   R.update(json.loads((ROOT/'evidence/p5a11-acceptance.json').read_text()))
   R.setdefault('failed_candidate_agent_executions',[]).extend(R.pop('real_agent_executions'))
   R['real_agent_executions']=[]
   real_agents_and_cleanup();R['passed']=True
  else:main()
 finally:
  policy(False)
  (ROOT/'evidence/p5a11-acceptance.json').write_text(json.dumps(R,ensure_ascii=False,indent=2))
