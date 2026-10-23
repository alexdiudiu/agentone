#!/usr/bin/env python3
import base64,hashlib,json,os,time,uuid
from pathlib import Path
import p1_acceptance as p1
from p45a2_acceptance import results
P='/agentone/v1';R={'run':p1.RUN,'checks':[],'executions':[]};p1.RESULT=R
api,check=p1.api,p1.check

def wait(eid):return p1.wait(eid,timeout=590)
def event(eid,seq):
 until=time.monotonic()+180
 while time.monotonic()<until:
  rows=api('GET',f'/api/v1/executions/{eid}/events')
  if any(x['kind']=='CAPABILITY_CALL' and json.loads(x['detail'])['seq']==seq for x in rows):return
  done=api('GET',f'/api/v1/executions/{eid}');assert done['state'] not in ('FAILED','CANCELED','SUCCEEDED'),done
  time.sleep(.15)
 raise AssertionError('Capability event timeout')

def main():
 R['revision']=api('GET','/health',uid=None)['revision']
 source=(p1.ROOT/'examples/langgraph-memory-agent/combined.py').read_bytes();asset=api('POST',P+'/assets',{'name':'combined-'+p1.RUN},expected=201)
 version=api('POST',P+f"/assets/{asset['id']}/versions",{'source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'langgraph-v1'},expected=201)
 ws=api('POST',P+'/workspaces',{'name':'combined-'+p1.RUN},expected=201)['id'];memory=api('POST',P+'/memory-namespaces',{'name':'combined-'+p1.RUN},expected=201)['id']
 session=api('POST',P+'/sessions',{'name':'combined-'+p1.RUN,'workspace_id':ws},expected=201)['id']
 R.update(asset_id=asset['id'],version_id=version['id'],workspace_id=ws,namespace_id=memory,session_id=session)
 def rev(kind,mcp=True,model=False,mem=False):
  body={'version_id':version['id'],'workspace_id':ws,'runtime_kind':kind,'timeout_seconds':90}
  if mcp:body['mcp_binding']={'server_id':'runtime-docs-v1','tools':['runtime_info']}
  if model:body['model_binding']={'connection_id':'deepseek-anthropic-v1'}
  if mem:body['memory_binding']={'namespace_id':memory,'operations':['get','put']}
  return api('POST',P+'/service-revisions',body,expected=201)['id']
 def invoke(ref,base,body,key=None,session_id=None,expected=202):
  payload={'expected_workspace_revision':base,'input':body}
  if session_id:payload['session_id']=session_id
  row=api('POST',P+f'/service-revisions/{ref}/executions',payload,key=key or p1.RUN+uuid.uuid4().hex,expected=expected)
  if expected==202:R['executions'].append(row['id']);return row['id']
 catalog=api('GET',P+'/mcp-catalog');assert set(catalog['tools'])=={'runtime_info','workspace_rules'}
 api('POST',P+'/service-revisions',{'version_id':version['id'],'workspace_id':ws,'mcp_binding':{'server_id':'https://arbitrary','tools':['runtime_info']}},expected=422)
 for endpoint in ('/sessions/'+session,):api('GET',P+endpoint,uid='user-b',expected=404)
 mcp_vm,mcp_micro=rev('vm'),rev('microvm')
 api('DELETE',P+f'/service-revisions/{mcp_vm}/mcp-binding',uid='user-b',expected=404)
 eid=invoke(mcp_vm,0,{'mode':'mcp_probe'});done=wait(eid);assert done['state']=='SUCCEEDED',done
 value=results(eid)['result'];assert value['listing']['ok'] and [x['name'] for x in value['listing']['tools']]==['runtime_info']
 assert value['first']['result']['memory_mb']==768 and value['second']['result']['memory_mb']==2000,value
 assert value['blocked']['error']=='TOOL_NOT_ALLOWED' and value['first']['sdk_version']=='2.3.0'
 R['mcp_evidence']=value;check('real_stdio_mcp_list_call_schema_allowlist_and_owner')
 eid=invoke(mcp_micro,0,{'mode':'mcp_probe','hold':True});event(eid,3);api('DELETE',P+f'/service-revisions/{mcp_micro}/mcp-binding');assert wait(eid)['state']=='SUCCEEDED'
 assert results(eid)['result']['second']['error']=='BINDING_REVOKED';check('live_mcp_revocation')
 model_vm=rev('vm',mcp=False,model=True)
 api('DELETE',P+f'/service-revisions/{model_vm}/model-binding',uid='user-b',expected=404)
 eid=invoke(model_vm,0,{'mode':'model_probe','hold':True,'prompt':'只回复OK。'+'中'*1100});event(eid,1);api('DELETE',P+f'/service-revisions/{model_vm}/model-binding');assert wait(eid)['state']=='SUCCEEDED'
 value=results(eid)['result'];assert value['first']['real_model_call'] and value['first']['usage']['output_tokens']>0,value
 assert value['second']['error']=='BINDING_REVOKED';R['model_evidence']={k:value['first'][k] for k in ('model','usage','real_model_call')};check('real_deepseek_model_usage_live_revocation_and_utf8_boundary')
 combined_vm,combined_micro=rev('vm',model=True,mem=True),rev('microvm',model=True,mem=True)
 evidence=[];first_key=p1.RUN+'session-first'
 for base,ref,kind in [(0,combined_vm,'vm'),(1,combined_micro,'microvm')]:
  eid=invoke(ref,base,{'kind':kind},first_key if base==0 else None,session)
  if base==0:api('DELETE',P+'/sessions/'+session,expected=409)
  done=wait(eid);assert done['state']=='SUCCEEDED',done
  item=results(eid);value=item['result'];assert item['model_mode']=='real_model' and value['real_model_call'] and value['model_mode']=='real_model'
  assert value['session_id']==session and value['runs']==base+1 and value['previous_workspace_runs']==base,value
  assert value['previous_memory']==(None if base==0 else {'runs':1,'last_kind':'vm'}),value
  tools=[x for x in value['trace'] if x['node']=='tool'];models=[x for x in value['trace'] if x['node']=='model']
  assert tools and models and all(x['real_model_call'] for x in models)
  assert any(x['arguments']=={'kind':kind} for x in tools),value
  events=api('GET',f'/api/v1/executions/{eid}/events');calls=[json.loads(x['detail']) for x in events if x['kind']=='CAPABILITY_CALL']
  assert set(x['capability'] for x in calls)=={'memory','mcp','model'}
  evidence.append({'runtime':kind,'result':value,'calls':calls})
 R['combined_evidence']=evidence
 detail=api('GET',P+'/sessions/'+session);assert len(detail['executions'])==2
 assert json.loads(base64.b64decode(api('GET',P+'/workspaces/'+ws)['files']['combined.json']))=={'runs':2,'last_kind':'microvm'}
 api('DELETE',P+'/sessions/'+session)
 assert invoke(combined_vm,0,{'kind':'vm'},first_key,session)==detail['executions'][0]['id']
 invoke(combined_micro,2,{'kind':'microvm'},session_id=session,expected=404)
 check('same_langgraph_real_model_mcp_memory_workspace_session_vm_microvm')
 eid=invoke(mcp_vm,2,{'mode':'mcp_probe','hold':True});event(eid,3);api('POST',f'/api/v1/executions/{eid}/cancel');assert wait(eid)['state']=='CANCELED'
 events=api('GET',f'/api/v1/executions/{eid}/events');assert max(json.loads(x['detail'])['seq'] for x in events if x['kind']=='CAPABILITY_CALL')==3
 assert api('GET',P+'/workspaces/'+ws)['revision']==2;check('cancel_capability_agent_without_later_calls_or_workspace_commit')
 api('DELETE',P+'/memory-namespaces/'+memory);api('DELETE',P+'/workspaces/'+ws)
 check('session_closed_legacy_retry_state_and_test_content_cleanup')

if __name__=='__main__':
 os.umask(0o077)
 try:main();R['passed']=True
 except Exception as error:R['passed']=False;R['error']=str(error);raise
 finally:(p1.ROOT/'evidence/p45b2/api-acceptance.json').write_text(json.dumps(R,ensure_ascii=False,indent=2)+'\n')
