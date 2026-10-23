#!/usr/bin/env python3
import json
import os
from pathlib import Path
import p1_acceptance as p1
import p2_acceptance as p2

RESULT={'run':p1.RUN,'checks':[],'executions':[]}
p1.RESULT=RESULT
api,check=p1.api,p1.check


def wait(eid,state=None):
    return p1.wait(eid,state,timeout=240)


def main():
    RESULT['revision']=api('GET','/health',uid=None)['revision']
    api('GET','/api/v1/admin/capacity',expected=403)
    summary=api('GET','/api/v1/admin/capacity',uid='admin')
    assert summary['reserved']['active']==0
    assert summary['budget']=={'max_active':1,'cpu':3,'memory_mb':3072,'per_user':1,'per_backend':1}
    check('admin_capacity_boundary_and_task_budget')
    expected=None
    for isolation,backend in [('any','container'),('dedicated_kernel','microvm'),('full_system','vm')]:
        eid=p1.create(runtime_kind='auto',required_isolation=isolation)
        done=wait(eid)
        assert done['state']=='SUCCEEDED',done
        assert done['request']['runtime_kind']=='auto'
        assert done['plan']['runtime_kind']==backend
        assert done['leases'][0]['provider']==backend
        assert len(done['plan']['candidates'])==3
        events=api('GET',f'/api/v1/executions/{eid}/events')
        assert any(x['kind']=='PLAN_SELECTED' for x in events)
        files=p2.files(eid)
        if expected is None: expected=files
        assert files==expected
    check('three_real_auto_routes_constraints_plans_and_identical_artifacts')
    for backend,isolation in [('container','dedicated_kernel'),('container','full_system'),('microvm','full_system')]:
        api('POST','/api/v1/executions',{'runtime_kind':backend,'required_isolation':isolation},key=p1.RUN+backend+isolation,expected=422)
    check('manual_isolation_conflict_rejected_before_lease')
    running=p1.create(runtime_kind='auto',required_isolation='full_system',startup_delay_seconds=30,timeout_seconds=60)
    wait(running,'RUNNING')
    queued=p1.create(runtime_kind='auto')
    # Wait for admission polling to persist the explanation.
    import time
    until=time.monotonic()+10
    while time.monotonic()<until:
        events=api('GET',f'/api/v1/executions/{queued}/events')
        if any(x['kind']=='QUEUE_BLOCKED' for x in events): break
        time.sleep(.2)
    assert any(x['kind']=='QUEUE_BLOCKED' and x['detail']=='GLOBAL_CAPACITY' for x in events)
    capacity=api('GET','/api/v1/admin/capacity',uid='admin')
    assert capacity['reserved']=={'active':1,'cpu':1,'memory_mb':768}
    api('POST',f'/api/v1/executions/{running}/cancel')
    assert wait(running)['state']=='CANCELED'
    assert wait(queued)['state']=='SUCCEEDED'
    assert api('GET','/api/v1/admin/capacity',uid='admin')['reserved']['active']==0
    check('auto_cross_backend_queue_explanation_reservation_and_cancel')
    # Retrying the same request preserves the initial plan.
    body={'runtime_kind':'auto','required_isolation':'dedicated_kernel'}
    first=api('POST','/api/v1/executions',body,key=p1.RUN+'pinned',expected=202)
    second=api('POST','/api/v1/executions',body,key=p1.RUN+'pinned',expected=202)
    assert first['id']==second['id'] and first['plan']==second['plan']
    RESULT['executions'].append(first['id'])
    assert wait(first['id'])['state']=='SUCCEEDED'
    check('idempotent_auto_plan_is_immutable')


if __name__=='__main__':
    os.umask(0o077)
    try:
        main();RESULT['passed']=True
    except Exception as error:
        RESULT['passed']=False;RESULT['error']=str(error);raise
    finally:
        Path('/opt/agent-one-lab/evidence/p4/api-acceptance.json').write_text(json.dumps(RESULT,ensure_ascii=False,indent=2)+'\n')
