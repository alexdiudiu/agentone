#!/usr/bin/env python3
import base64
import hashlib
import json
import os
import subprocess
import time
import uuid
from pathlib import Path
import p1_acceptance as p1

RESULT={'run':p1.RUN,'checks':[],'executions':[], 'fixture':'independent standard-library contract example; not external framework/model acceptance'}
p1.RESULT=RESULT
api,check=p1.api,p1.check
PREFIX='/agentone/v1'


def wait(eid,state=None):
    return p1.wait(eid,state,timeout=240)


def invoke(rev,base=0,mode='count',key=None,expected=202):
    row=api('POST',PREFIX+f'/service-revisions/{rev}/executions',{'expected_workspace_revision':base,'input':{'mode':mode}},key=key or p1.RUN+uuid.uuid4().hex,expected=expected)
    if expected==202: RESULT['executions'].append(row['id']);return row['id']
    return row


def main():
    RESULT['revision']=api('GET','/health',uid=None)['revision']
    source=(p1.ROOT/'examples/agent-contract/agent.py').read_bytes()
    asset=api('POST',PREFIX+'/assets',{'name':'contract-'+p1.RUN},expected=201)
    version=api('POST',PREFIX+f"/assets/{asset['id']}/versions",{'source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest()},expected=201)
    workspace=api('POST',PREFIX+'/workspaces',{'name':'persist-'+p1.RUN},expected=201)
    wid=workspace['id'];RESULT['workspace_id']=wid
    def revision(kind,timeout=60):
        return api('POST',PREFIX+'/service-revisions',{'version_id':version['id'],'workspace_id':wid,'runtime_kind':kind,'timeout_seconds':timeout},expected=201)['id']
    micro,vm=revision('microvm'),revision('vm')
    RESULT['service_revisions']=[micro,vm]
    for route in (f'/versions/{version["id"]}',f'/workspaces/{wid}',f'/service-revisions/{micro}'):
        api('GET',PREFIX+route,uid='user-b',expected=404)
    api('POST',PREFIX+'/service-revisions',{'version_id':version['id'],'workspace_id':wid},uid='user-b',expected=404)
    api('POST',PREFIX+'/service-revisions',{'version_id':version['id'],'workspace_id':wid,'runtime_kind':'container'},expected=422)
    check('immutable_agent_references_owner_scope_and_independent_kernel')
    first=invoke(micro)
    assert wait(first)['state']=='SUCCEEDED'
    ws=api('GET',PREFIX+'/workspaces/'+wid)
    assert ws['revision']==1 and json.loads(base64.b64decode(ws['files']['state.json']))=={'count':1}
    second=invoke(vm,1)
    done=wait(second);assert done['state']=='SUCCEEDED',done
    assert done['plan']['memory_mb']==768 and done['plan']['runtime_kind']=='vm'
    ws=api('GET',PREFIX+'/workspaces/'+wid)
    assert ws['revision']==2 and json.loads(base64.b64decode(ws['files']['state.json']))=={'count':2}
    artifacts=api('GET',f'/api/v1/executions/{second}/artifacts')
    assert {x['name'] for x in artifacts}=={'result.json','workspace-commit.json'}
    for item in artifacts:
        raw=api('GET',f"/api/v1/artifacts/{item['id']}/download",binary=True)
        assert hashlib.sha256(raw).hexdigest()==item['sha256']
        if item['name']=='result.json': assert json.loads(raw)['result']['previous']==1
    check('microvm_to_small_vm_cross_execution_workspace_and_artifacts')
    for mode in ('exit','invalid','symlink','escape'):
        eid=invoke(micro,2,mode)
        assert wait(eid)['state']=='FAILED',eid
        assert api('GET',PREFIX+'/workspaces/'+wid)['revision']==2
    check('nonzero_protocol_symlink_and_escape_fail_without_committing')
    timed=invoke(revision('microvm',1),2,'delay')
    done=wait(timed);assert done['error']=='EXECUTION_TIMEOUT',done
    assert api('GET',PREFIX+'/workspaces/'+wid)['revision']==2
    check('agent_timeout_does_not_commit')
    key=p1.RUN+'agent-idem'
    running=invoke(micro,2,'delay',key)
    assert invoke(micro,2,'delay',key)==running
    wait(running,'RUNNING')
    from provider.cube import CubeAdapter, CubeInstance
    import tempfile
    with tempfile.TemporaryDirectory() as probe:
        adapter=CubeAdapter(probe)
        lease=next(x for x in api('GET','/api/v1/admin/runtime-leases',uid='admin') if x['execution_id']==running)
        instance=CubeInstance(adapter,lease['backend_instance_id'])
        until=time.monotonic()+10
        while True:
            try:
                assert json.loads(adapter.get_file(instance,'data/state.json'))=={'count':999}
                break
            except (ValueError,AssertionError):
                if time.monotonic()>until: raise
                time.sleep(.2)
    RESULT['uncommitted_guest_change_observed']=True
    invoke(vm,2,expected=409)
    api('PUT',PREFIX+f'/workspaces/{wid}/files',{'expected_revision':2,'files':{}},expected=409)
    api('DELETE',PREFIX+'/workspaces/'+wid,expected=409)
    api('POST',f'/api/v1/executions/{running}/cancel')
    assert wait(running)['state']=='CANCELED'
    assert api('GET',PREFIX+'/workspaces/'+wid)['revision']==2
    assert json.loads(base64.b64decode(api('GET',PREFIX+'/workspaces/'+wid)['files']['state.json']))=={'count':2}
    check('busy_lock_idempotency_and_cancel_without_commit')
    interrupted=invoke(micro,2,'delay');wait(interrupted,'RUNNING')
    cfg=p1.ROOT/'deploy/p1/compose.yaml'
    args=['docker','compose','--env-file',str(cfg.parent/'.env'),'-f',str(cfg)]
    env={k:v for k,v in os.environ.items() if k not in {'PROVIDER_IMAGE','PROVIDER_REVISION','DOCKER_GID'}}
    cid=subprocess.check_output(args+['ps','-q','worker'],text=True,env=env).strip()
    subprocess.run(['docker','kill','--signal','KILL',cid],check=True,capture_output=True)
    subprocess.run(args+['up','-d','worker'],check=True,capture_output=True,env=env)
    done=wait(interrupted);assert done['error']=='WORKER_RESTARTED',done
    assert api('GET',PREFIX+'/workspaces/'+wid)['revision']==2
    check('worker_sigkill_recovery_keeps_last_committed_snapshot')
    api('PUT',PREFIX+f'/workspaces/{wid}/files',{'expected_revision':1,'files':{}},expected=409)
    api('PUT',PREFIX+f'/workspaces/{wid}/files',{'expected_revision':2,'files':{'../x':'eA=='}},expected=422)
    api('PUT',PREFIX+f'/workspaces/{wid}/files',{'expected_revision':2,'files':{'big':base64.b64encode(b'x'*32001).decode()}},expected=422)
    check('workspace_cas_paths_and_file_quota')
    api('DELETE',PREFIX+'/workspaces/'+wid,uid='user-b',expected=404)
    api('DELETE',PREFIX+'/workspaces/'+wid)
    api('GET',PREFIX+'/workspaces/'+wid,expected=404)
    invoke(micro,2,expected=404)
    check('workspace_delete_removes_content_and_prevents_new_calls')


if __name__=='__main__':
    os.umask(0o077)
    try:
        main();RESULT['passed']=True
    except Exception as error:
        RESULT['passed']=False;RESULT['error']=str(error);raise
    finally:
        (p1.ROOT/'evidence/p45a/api-acceptance.json').write_text(json.dumps(RESULT,ensure_ascii=False,indent=2)+'\n')
