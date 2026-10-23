#!/usr/bin/env python3
import base64,hashlib,json,os,time,uuid
from pathlib import Path
import p1_acceptance as p1

P='/agentone/v1'
RESULT={'run':p1.RUN,'checks':[],'executions':[],'framework':'langgraph','model_mode':'deterministic_stub','real_model_acceptance':False}
p1.RESULT=RESULT
api,check=p1.api,p1.check


def wait(eid,state=None):return p1.wait(eid,state,timeout=590)


def results(eid):
    rows=api('GET',f'/api/v1/executions/{eid}/artifacts')
    item=next(x for x in rows if x['name']=='result.json')
    raw=api('GET',f"/api/v1/artifacts/{item['id']}/download",binary=True)
    assert hashlib.sha256(raw).hexdigest()==item['sha256']
    return json.loads(raw)


def invoke(ref,revision,body=None,key=None):
    row=api('POST',P+f'/service-revisions/{ref}/executions',{'expected_workspace_revision':revision,'input':body or {}},key=key or p1.RUN+uuid.uuid4().hex,expected=202)
    RESULT['executions'].append(row['id']);return row['id']


def event(eid,kind,timeout=180):
    until=time.monotonic()+timeout
    while time.monotonic()<until:
        rows=api('GET',f'/api/v1/executions/{eid}/events')
        matches=[x for x in rows if x['kind']==kind]
        if matches:return matches[-1]
        done=api('GET',f'/api/v1/executions/{eid}')
        assert done['state'] not in ('FAILED','CANCELED'),done
        time.sleep(.3)
    raise AssertionError('Event timeout '+kind)


def main():
    RESULT['revision']=api('GET','/health',uid=None)['revision']
    source=(p1.ROOT/'examples/langgraph-agent/agent.py').read_bytes();digest=hashlib.sha256(source).hexdigest()
    asset=api('POST',P+'/assets',{'name':'langgraph-'+p1.RUN},expected=201)
    body={'source_b64':base64.b64encode(source).decode(),'sha256':digest,'dependency_profile':'langgraph-v1'}
    version=api('POST',P+f"/assets/{asset['id']}/versions",body,expected=201)
    assert version['dependency_profile']=='langgraph-v1' and version['model_mode']=='deterministic_stub'
    api('POST',P+f"/assets/{asset['id']}/versions",{**body,'dependency_profile':'https://arbitrary/dependency.zip'},expected=422)
    ws=api('POST',P+'/workspaces',{'name':'graph-state-'+p1.RUN},expected=201);wid=ws['id']
    RESULT.update(version_id=version['id'],agent_sha256=digest,dependency_sha256=version['dependency_sha256'],workspace_id=wid)
    def revision(kind,timeout=60):
        return api('POST',P+'/service-revisions',{'version_id':version['id'],'workspace_id':wid,'runtime_kind':kind,'timeout_seconds':timeout},expected=201)['id']
    vm,micro=revision('vm'),revision('microvm')
    check('immutable_dependency_profile_unknown_profile_rejected')
    evidence=[]
    for base,ref,kind,answer in [(0,vm,'vm',7),(1,micro,'microvm',11)]:
        eid=invoke(ref,base);done=wait(eid);assert done['state']=='SUCCEEDED',done
        assert done['plan']['runtime_kind']==kind
        if kind=='vm':assert done['plan']['memory_mb']==768
        item=results(eid);value=item['result']
        assert item['dependency_profile']=='langgraph-v1' and item['dependency_sha256']==version['dependency_sha256']
        assert item['model_mode']=='deterministic_stub' and value['real_model_call'] is False
        assert value['packages']['langgraph']=='1.2.16'
        assert value['module_origin'].startswith('/workspace/vendor/langgraph/')
        assert value['model_calls']==2 and [x['node'] for x in value['trace']]==['llm_call','tool_node','llm_call']
        assert value['trace'][1]['tool']=='add' and value['answer']==answer and value['run_count']==base+1
        events=api('GET',f'/api/v1/executions/{eid}/events')
        ready=json.loads(next(x['detail'] for x in events if x['kind']=='DEPENDENCY_READY'))
        assert ready['verified_sha256']==version['dependency_sha256'] and ready['abi']['python']==[3,12]
        evidence.append({'runtime':kind,'result':value,'dependency':ready})
    RESULT['guest_evidence']=evidence
    state=api('GET',P+'/workspaces/'+wid)
    assert state['revision']==2 and json.loads(base64.b64decode(state['files']['arithmetic.json']))=={'last_result':11,'runs':2}
    check('real_langgraph_on_small_vm_and_microvm_with_same_version_and_workspace')
    # Stop during actual multi-chunk transfer, before dependency import/Agent execution.
    canceled=invoke(vm,2)
    progress=event(canceled,'DEPENDENCY_PROGRESS')
    assert json.loads(progress['detail'])['confirmed_chunks_at_least']>=98
    api('POST',f'/api/v1/executions/{canceled}/cancel');assert wait(canceled)['state']=='CANCELED'
    assert api('GET',P+'/workspaces/'+wid)['revision']==2
    check('cancel_during_verified_chunk_transfer_releases_without_commit')
    # The real graph runs and writes a private working copy, then times out before commit.
    timed=invoke(revision('microvm',1),2,{'mode':'delay_after_write'})
    done=wait(timed);assert done['error']=='EXECUTION_TIMEOUT',done
    assert api('GET',P+'/workspaces/'+wid)['revision']==2
    check('real_framework_timeout_does_not_commit')
    api('DELETE',P+'/workspaces/'+wid)
    check('framework_workspace_deleted_after_recovery')


if __name__=='__main__':
    os.umask(0o077)
    try:main();RESULT['passed']=True
    except Exception as error:RESULT['passed']=False;RESULT['error']=str(error);raise
    finally:(p1.ROOT/'evidence/p45a2/api-acceptance.json').write_text(json.dumps(RESULT,ensure_ascii=False,indent=2)+'\n')
