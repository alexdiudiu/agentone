#!/usr/bin/env python3
import base64,hashlib,json,os,time,uuid
import p1_acceptance as p1
from p45a2_acceptance import results

P='/agentone/v1'
RESULT={'run':p1.RUN,'checks':[],'executions':[],'model_mode':'deterministic_stub','real_model_acceptance':False,'mcp_acceptance':False}
p1.RESULT=RESULT
api,check=p1.api,p1.check


def wait(eid):return p1.wait(eid,timeout=590)


def call_event(eid,seq):
    until=time.monotonic()+180
    while time.monotonic()<until:
        events=api('GET',f'/api/v1/executions/{eid}/events')
        if any(x['kind']=='CAPABILITY_CALL' and json.loads(x['detail'])['seq']==seq for x in events):return
        done=api('GET',f'/api/v1/executions/{eid}')
        assert done['state'] not in ('FAILED','CANCELED','SUCCEEDED'),done
        time.sleep(.15)
    raise AssertionError('No capability event')


def main():
    RESULT['revision']=api('GET','/health',uid=None)['revision']
    source=(p1.ROOT/'examples/langgraph-memory-agent/agent.py').read_bytes()
    asset=api('POST',P+'/assets',{'name':'memory-'+p1.RUN},expected=201)
    version=api('POST',P+f"/assets/{asset['id']}/versions",{'source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'langgraph-v1'},expected=201)
    ws=api('POST',P+'/workspaces',{'name':'memory-ws-'+p1.RUN},expected=201)['id']
    memory=api('POST',P+'/memory-namespaces',{'name':'counter-'+p1.RUN},expected=201)['id']
    RESULT.update(version_id=version['id'],agent_sha256=version['sha256'],namespace_id=memory,workspace_id=ws)
    def revision(kind,ops=('get','put'),timeout=60):
        return api('POST',P+'/service-revisions',{'version_id':version['id'],'workspace_id':ws,'runtime_kind':kind,'timeout_seconds':timeout,'memory_binding':{'namespace_id':memory,'operations':list(ops)}},expected=201)['id']
    def invoke(ref,body=None):
        eid=api('POST',P+f'/service-revisions/{ref}/executions',{'expected_workspace_revision':0,'input':body or {}},key=p1.RUN+uuid.uuid4().hex,expected=202)['id']
        RESULT['executions'].append(eid);return eid
    for suffix in ('','/events'):
        api('GET',P+'/memory-namespaces/'+memory+suffix,uid='user-b',expected=404)
    api('DELETE',P+'/memory-namespaces/'+memory,uid='user-b',expected=404)
    api('POST',P+'/service-revisions',{'version_id':version['id'],'workspace_id':ws,'memory_binding':{'namespace_id':memory,'operations':['get'],'url':'http://arbitrary'}},expected=422)
    foreign=api('POST',P+'/memory-namespaces',{'name':'foreign-'+p1.RUN},uid='user-b',expected=201)['id']
    api('POST',P+'/service-revisions',{'version_id':version['id'],'workspace_id':ws,'memory_binding':{'namespace_id':foreign,'operations':['get']}},expected=404)
    api('DELETE',P+'/memory-namespaces/'+foreign,uid='user-b')
    vm,micro=revision('vm'),revision('microvm')
    api('DELETE',P+f'/service-revisions/{vm}/memory-binding',uid='user-b',expected=404)
    check('owner_scoping_binding_allowlist_and_no_arbitrary_url')
    guest=[]
    for ref,kind,expected in ((vm,'vm',7),(micro,'microvm',11)):
        eid=invoke(ref);done=wait(eid);assert done['state']=='SUCCEEDED',done
        value=results(eid)['result'];assert value['answer']==expected and value['memory_writes']==[{'seq':2,'ok':True}],value
        assert value['packages']['langgraph']=='1.2.16' and value['model_calls']==2
        assert done['plan']['runtime_kind']==kind
        if kind=='vm':assert done['plan']['memory_mb']==768
        guest.append({'runtime':kind,'result':value})
        assert api('GET',P+'/workspaces/'+ws)['revision']==0
    RESULT['guest_evidence']=guest
    check('real_graph_vm_microvm_memory_handoff_without_workspace_commit')
    readonly=revision('vm',('get',))
    eid=invoke(readonly);assert wait(eid)['state']=='SUCCEEDED'
    value=results(eid)['result'];assert value['memory_read']['value']==11 and value['memory_writes'][0]['error']=='OPERATION_NOT_ALLOWED'
    check('readonly_binding_write_denied')
    # Revoke between two writes in the same actual guest execution.
    eid=invoke(vm,{'mode':'hold_after_memory_write'})
    call_event(eid,2);api('DELETE',P+f'/service-revisions/{vm}/memory-binding')
    assert wait(eid)['state']=='SUCCEEDED'
    value=results(eid)['result'];assert value['memory_writes'][0]['ok'] and value['memory_writes'][1]['error']=='BINDING_REVOKED',value
    check('live_revocation_prevents_second_write')
    # An already committed memory operation survives cancellation; no second operation.
    eid=invoke(micro,{'mode':'hold_after_memory_write'});call_event(eid,2)
    api('POST',f'/api/v1/executions/{eid}/cancel');assert wait(eid)['state']=='CANCELED'
    events=api('GET',f'/api/v1/executions/{eid}/events')
    assert [json.loads(x['detail'])['seq'] for x in events if x['kind']=='CAPABILITY_CALL']==[1,2]
    # Read-only execution proves the persisted value is 19, not delayed write 999.
    eid=invoke(readonly);assert wait(eid)['state']=='SUCCEEDED'
    value=results(eid)['result'];assert value['memory_read']['value']==19,value
    assert api('GET',P+'/workspaces/'+ws)['revision']==0
    check('cancel_blocks_later_calls_prior_memory_commit_preserved')
    events=api('GET',P+'/memory-namespaces/'+memory+'/events')
    assert events and all(set(x)=={'cursor','execution_id','seq','op','status','created_at'} for x in events)
    assert api('GET',P+'/memory-namespaces/'+memory+'/events?after='+str(events[-1]['cursor']))==[]
    RESULT['audit_count']=len(events)
    api('DELETE',P+'/memory-namespaces/'+memory)
    api('GET',P+'/memory-namespaces/'+memory,expected=404)
    eid=invoke(micro);done=wait(eid);assert done['state']=='FAILED',done
    events=api('GET',f'/api/v1/executions/{eid}/events')
    assert any(x['kind']=='CAPABILITY_CALL' and json.loads(x['detail'])['status']=='NAMESPACE_DELETED' for x in events)
    api('DELETE',P+'/workspaces/'+ws)
    check('bounded_metadata_audit_delete_scrub_and_future_call_denial')


if __name__=='__main__':
    os.umask(0o077)
    try:main();RESULT['passed']=True
    except Exception as error:RESULT['passed']=False;RESULT['error']=str(error);raise
    finally:(p1.ROOT/'evidence/p45b1/api-acceptance.json').write_text(json.dumps(RESULT,ensure_ascii=False,indent=2)+'\n')
