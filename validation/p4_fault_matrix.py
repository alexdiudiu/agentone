#!/usr/bin/env python3
"""Authorized host validation container only; isolated ledgers, real runtimes, no production fault flags."""
import json
import logging
import os
import tempfile
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from provider.adapter import DockerAdapter
from provider.cube import CubeAdapter
from provider.vm import VMAdapter
from provider.db import Store
from provider.worker import Worker

ROOT=Path('/src')
RESULT={'checks':[], 'scope':'real runtimes with isolated temporary ledgers; faults at controlled transport/response/cleanup boundaries'}


class Proxy:
    def __init__(self, real):
        self.real=real;self.fail_destroy=False;self.lose_create=False;self.created=[]
    def __getattr__(self,key):
        return getattr(self.real,key)
    def create(self,lease):
        instance=self.real.create(lease);self.created.append(instance.id)
        if self.lose_create:
            self.lose_create=False
            raise TimeoutError('controlled loss after real create')
        return instance
    def destroy(self,lease):
        if self.fail_destroy:
            raise ConnectionError('controlled destroy transport failure')
        return self.real.destroy(lease)


def check(kind,name):
    RESULT['checks'].append({'runtime':kind,'name':name,'passed':True})
    print('PASS:',kind,name,flush=True)


def submit(store,kind,key):
    eid=store.submit('test',{'runtime_kind':kind,'timeout_seconds':30,'startup_delay_seconds':0},key)
    return eid,store.admit()


def unavailable(kind,root):
    if kind=='vm': return VMAdapter('/tmp/agentone-no-such-broker.sock')
    if kind=='microvm': return CubeAdapter(root,endpoint='http://127.0.0.1:1')
    import docker
    obj=DockerAdapter()
    obj.client=docker.DockerClient(base_url='unix:///tmp/agentone-no-such-docker.sock',version='1.45',timeout=2)
    return obj


def matrix(kind):
    with tempfile.TemporaryDirectory(prefix='p4-fault-') as folder:
        store=Store(folder);store.init();store.seed_users({'test':{'token':'test-'+'x'*40,'role':'user'}})
        real={'container':lambda:DockerAdapter(),'microvm':lambda:CubeAdapter(folder),'vm':lambda:VMAdapter()}[kind]()
        proxy=Proxy(real)
        worker=Worker(store,{kind:proxy},ROOT/'validation/p0/workload')
        leases=[]
        try:
            eid,(row,lease)=submit(store,kind,'lost-create');leases.append(lease)
            proxy.lose_create=True
            try: proxy.create(lease)
            except TimeoutError: pass
            else: raise AssertionError('fault not triggered')
            again=proxy.create(lease)
            assert proxy.created==[again.id,again.id],proxy.created
            again.start()
            # Reopen the ledger as a replacement Worker would; it must terminate and clean the same instance.
            Worker(Store(folder),{kind:real}).recover()
            assert store.query('SELECT state,error FROM infra_executions WHERE id=?',(eid,))[0]['error']=='WORKER_RESTARTED'
            assert store.query('SELECT state FROM runtime_leases WHERE id=?',(lease['id'],))[0]['state']=='RELEASED'
            check(kind,'lost_real_create_response_reconciles_same_instance_and_restart_cleans')

            eid,(row,lease)=submit(store,kind,'destroy-failure');leases.append(lease)
            proxy.fail_destroy=True
            worker.run_one(row,lease)
            execution=store.query('SELECT state FROM infra_executions WHERE id=?',(eid,))[0]
            assert execution['state']=='SUCCEEDED',execution
            assert store.capacity()['cleanup_failed']==1
            queued=store.submit('test',{'runtime_kind':kind,'timeout_seconds':30,'startup_delay_seconds':0},'blocked-by-cleanup')
            assert store.admit() is None
            assert store.capacity()['reserved']['active']==1
            proxy.fail_destroy=False;worker.recover()
            assert store.capacity()['reserved']['active']==0
            assert store.query('SELECT state,log FROM runtime_jobs WHERE execution_id=?',(eid,))[0]['state']=='SUCCEEDED'
            assert len(store.query('SELECT * FROM artifacts WHERE execution_id=?',(eid,)))==2
            store.cancel(queued)
            check(kind,'real_job_cleanup_failure_holds_capacity_retry_preserves_success_and_artifacts')

            eid,(row,lease)=submit(store,kind,'transport-outage');leases.append(lease)
            bad=unavailable(kind,folder)
            Worker(store,{kind:bad},ROOT/'validation/p0/workload').run_one(row,lease)
            assert store.query('SELECT state FROM infra_executions WHERE id=?',(eid,))[0]['state']=='FAILED'
            assert store.capacity()['cleanup_failed']==1
            Worker(store,{kind:real}).recover()
            assert store.capacity()['reserved']['active']==0
            check(kind,'actual_missing_transport_fails_without_fallback_and_recovers')

            eid,(row,lease)=submit(store,kind,'lease-expiry');leases.append(lease)
            instance=real.create(lease);instance.start()
            lease['expires_at']=time.time()-1
            Worker(store,{kind:real},ROOT/'validation/p0/workload').run_one(row,lease)
            actual=store.query('SELECT state,error FROM infra_executions WHERE id=?',(eid,))[0]
            assert actual=={'state':'FAILED','error':'LEASE_EXPIRED'},actual
            assert store.capacity()['reserved']['active']==0
            check(kind,'real_existing_instance_lease_expiry_terminates_and_releases')
        finally:
            for lease in leases: real.destroy(lease)
            assert store.capacity()['reserved']['active']==0


if __name__=='__main__':
    os.umask(0o077)
    logging.basicConfig(level=logging.CRITICAL)
    try:
        for kind in ('container','microvm','vm'): matrix(kind)
        RESULT['passed']=True
    except Exception as error:
        RESULT['passed']=False;RESULT['error']=repr(error);raise
    finally:
        Path('/evidence/fault-matrix.json').write_text(json.dumps(RESULT,indent=2)+'\n')
