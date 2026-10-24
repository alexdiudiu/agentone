"""Real three-runtime contract/cleanup compatibility, isolated operator-reviewed reference."""
import base64,hashlib,json,secrets,sys,time
from pathlib import Path
from provider.db import Store
from provider.conversations import Conversations
from provider.agent_domain import AgentDomain
from provider.adapter import DockerAdapter
from provider.cube import CubeAdapter
from provider.vm import VMAdapter
from provider.worker import Worker
OWNER='v02-runtime-check'

def prepare():
 s=Store();s.init();assert not s.query('SELECT * FROM users')
 s.seed_users({OWNER:{'role':'user','token':secrets.token_urlsafe(40),'grants':['register','publish','invoke','workspace_write']}})
 source=Path('/app/examples/conversation_csv/agent.py').read_bytes()
 p=Conversations(s).register(OWNER,{'name':'Reviewed CSV reference','source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external'},'register')
 (s.root/'integration-prepare.json').write_text(json.dumps({'product_id':p['id'],'owner':OWNER,'version_id':p['version_id'],'source_sha256':p['sha256'],'dependency_profile':'stdlib-v1','dependency_sha256':None}))

def main():
 s=Store();s.init();state=json.loads((s.root/'integration-prepare.json').read_text());domain=Conversations(s)
 adapters={'container':DockerAdapter(),'microvm':CubeAdapter(),'vm':VMAdapter()};w=Worker(s,adapters);checks=[];started=time.monotonic()
 try:
  hashes=[]
  for kind in adapters:
   eid=s.submit(OWNER,{'runtime_kind':kind,'timeout_seconds':90,'startup_delay_seconds':0},'builtin-'+kind);w.tick()
   execution=s.query('SELECT state FROM infra_executions WHERE id=?',(eid,))[0];assert execution['state']=='SUCCEEDED'
   items=s.query('SELECT name,sha256 FROM artifacts WHERE execution_id=? ORDER BY name',(eid,));assert len(items)==2;hashes.append(items)
   checks.append({'kind':'v1_builtin','runtime':kind,'execution_id':eid,'passed':True})
  assert hashes[0]==hashes[1]==hashes[2]
  policy={'timeout_seconds':180,'memory_operations':[],'mcp_tools':[],'model':False}
  for kind in adapters:
   pub=domain.publish(OWNER,state['product_id'],policy|{'runtime_kind':kind},'','publish-'+kind);conv=domain.create(OWNER,pub['id'],'create-'+kind)
   for i,total in enumerate((450,600)):
    view=domain.get(OWNER,conv['id']);ws=AgentDomain(s).get_workspace(OWNER,conv['workspace_id'])
    domain.upload_csv(OWNER,conv['id'],{'expected_version':view['version'],'expected_workspace_revision':ws['revision'],'csv_text':'amount\n'+str(total)+'\n'},'csv-'+str(i))
    ws=AgentDomain(s).get_workspace(OWNER,conv['workspace_id'])
    t=domain.submit(OWNER,conv['id'],{'expected_version':view['version'],'expected_workspace_revision':ws['revision'],'input':{'text':'first-'+kind if i==0 else 'compare previous total'}},'turn-'+str(i));w.tick()
    assert domain.get(OWNER,conv['id'])['turns'][-1]['state']=='SUCCEEDED'
    result=json.loads(s.query('SELECT output_json FROM conversation_results WHERE execution_id=?',(t['execution_id'],))[0]['output_json']);assert result['result']['total']==str(total)
    checks.append({'kind':'v2_conversation','runtime':kind,'execution_id':t['execution_id'],'total':total,'passed':True})
  # Explicit queued cancellation and real execution timeout remain unchanged.
  eid=s.submit(OWNER,{'runtime_kind':'container','timeout_seconds':60,'startup_delay_seconds':0},'queued-cancel');s.cancel(eid);assert s.query('SELECT state FROM infra_executions WHERE id=?',(eid,))[0]['state']=='CANCELED'
  eid=s.submit(OWNER,{'runtime_kind':'container','timeout_seconds':1,'startup_delay_seconds':10},'timeout');w.tick();assert s.query('SELECT error FROM infra_executions WHERE id=?',(eid,))[0]['error']=='EXECUTION_TIMEOUT'
  # Crash fixture creates an actual managed container then hands recovery its durable lease.
  eid=s.submit(OWNER,{'runtime_kind':'container','timeout_seconds':60,'startup_delay_seconds':0},'recovery');execution,lease=s.admit();assert execution['id']==eid
  instance=adapters['container'].create(lease);instance.start();s.set_lease(lease['id'],'READY',instance.id);s.transition(eid,'RUNNING');w.recover()
  assert s.query('SELECT error FROM infra_executions WHERE id=?',(eid,))[0]['error']=='WORKER_RESTARTED'
  assert not s.query("SELECT * FROM runtime_leases WHERE state!='RELEASED'")
  assert all(not a.list_managed() for a in adapters.values())
  report={'passed':True,'checks':checks,'three_runtime_builtin_artifacts_equal':True,'queued_cancel':True,'real_timeout':True,'real_orphan_recovery':True,'managed_instances_after':0,'schema':s.query('SELECT max(version) n FROM schema_version')[0]['n'],'elapsed_seconds':round(time.monotonic()-started,2)}
  (s.root/'v25-integration.json').write_text(json.dumps(report,indent=2)+'\n')
 finally:w.recover();assert all(not a.list_managed() for a in adapters.values())

if __name__=='__main__':prepare() if '--prepare' in sys.argv else main()
